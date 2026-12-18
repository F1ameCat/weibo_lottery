# -*- coding: utf-8 -*-
"""
微博转发抽奖助手 · 图形界面
============================

纯标准库 tkinter 实现，无需安装第三方包。

用法：双击「抽奖界面.bat」，或运行
    python gui.py
"""

import csv
import json
import os
import queue
import subprocess
import sys
import threading
import traceback
import webbrowser
import tkinter as tk
from tkinter import messagebox, scrolledtext, ttk

APP_DIR = os.path.dirname(os.path.abspath(__file__))
if APP_DIR not in sys.path:
    sys.path.insert(0, APP_DIR)

import weibo_lottery as core  # noqa: E402

CONFIG_PATH = os.path.join(APP_DIR, "config.json")
OUT_BASE = os.path.join(APP_DIR, "输出")
FONT = "Microsoft YaHei UI"


def open_path(path):
    if hasattr(os, "startfile"):
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


class QueueWriter:
    """把后台线程的 print 输出转发给界面日志框。"""

    def __init__(self, q):
        self.q = q

    def write(self, s):
        if s:
            self.q.put(("log", s))
        return len(s) if s else 0

    def flush(self):
        pass

    def isatty(self):
        return False


class PrizeRow:
    """奖品配置的一行：名称 / 数量 / 候选倍率 / 删除。"""

    def __init__(self, app, parent, name="", quantity=1, multiplier=3):
        self.app = app
        self.frame = ttk.Frame(parent)
        self.frame.pack(fill="x", pady=2)
        self.frame.columnconfigure(0, weight=1)

        self.name_var = tk.StringVar(value=str(name or ""))
        self.qty_var = tk.StringVar(value=str(quantity or 1))
        self.mult_var = tk.StringVar(value=str(multiplier or 3))

        self.name_entry = ttk.Entry(self.frame, textvariable=self.name_var)
        self.name_entry.grid(row=0, column=0, sticky="ew")
        self.qty_spin = ttk.Spinbox(self.frame, from_=1, to=9999, width=6,
                                    textvariable=self.qty_var)
        self.qty_spin.grid(row=0, column=1, sticky="w", padx=(8, 0))
        self.mult_spin = ttk.Spinbox(self.frame, from_=1, to=10, width=5,
                                     textvariable=self.mult_var)
        self.mult_spin.grid(row=0, column=2, sticky="w", padx=(8, 0))
        self.del_btn = ttk.Button(self.frame, text="✕", width=3,
                                  command=lambda: app._remove_prize_row(self))
        self.del_btn.grid(row=0, column=3, padx=(8, 0))

        for w in (self.frame, self.name_entry, self.qty_spin, self.mult_spin):
            w.bind("<MouseWheel>", app._on_prize_wheel)


class App:
    def __init__(self, root):
        self.root = root
        self.q = queue.Queue()
        self.cfg = core.load_config(CONFIG_PATH)
        self.busy = False
        self.buttons = []
        self.last_outdir = core.latest_outdir(OUT_BASE)
        self._setup_window()
        self._build_ui()
        self._load_fields()
        if self.last_outdir:
            self._load_results(self.last_outdir)
            self.status_var.set("已载入上次结果：%s" % os.path.basename(self.last_outdir))
        self._poll()

    # ------------------------------------------------------------------ UI -- #
    def _setup_window(self):
        root = self.root
        root.title("微博转发抽奖助手")
        root.geometry("1000x900")
        root.minsize(880, 760)
        root.option_add("*Font", (FONT, 10))
        try:
            self.root.configure(bg="#f5f6f8")
        except Exception:
            pass
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.report_callback_exception = self._on_tk_error

        style = ttk.Style()
        try:
            if "vista" in style.theme_names():
                style.theme_use("vista")
        except Exception:
            pass
        style.configure("TLabelframe.Label", font=(FONT, 10, "bold"))
        style.configure("TButton", font=(FONT, 10), padding=(12, 6))

    def _build_ui(self):
        outer = ttk.Frame(self.root, padding=(18, 14, 18, 12))
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(6, weight=1)

        # 标题
        head = ttk.Frame(outer)
        head.grid(row=0, column=0, sticky="ew")
        ttk.Label(head, text="微博转发抽奖助手",
                  font=(FONT, 20, "bold")).pack(anchor="w")
        ttk.Label(head, text="填好链接和奖品信息，自动抓取转发、筛选抽奖号并随机抽取候选。",
                  foreground="#666666").pack(anchor="w", pady=(2, 0))

        # 抽奖设置
        form = ttk.LabelFrame(outer, text=" 抽奖设置 ", padding=(14, 8, 14, 10))
        form.grid(row=1, column=0, sticky="ew", pady=(12, 8))
        form.columnconfigure(1, weight=1)

        ttk.Label(form, text="抽奖微博链接").grid(row=0, column=0, sticky="w",
                                              pady=5, padx=(0, 12))
        self.url_var = tk.StringVar()
        ttk.Entry(form, textvariable=self.url_var).grid(row=0, column=1, columnspan=2,
                                                        sticky="ew", pady=5)

        ttk.Label(form, text="必须关注的账号").grid(row=1, column=0, sticky="w",
                                              pady=5, padx=(0, 12))
        self.target_var = tk.StringVar()
        ttk.Entry(form, textvariable=self.target_var).grid(row=1, column=1, sticky="ew",
                                                           pady=5)
        ttk.Label(form, text="可填数字 uid、昵称，或主页链接 weibo.com/u/数字",
                  foreground="#777777").grid(row=1, column=2, sticky="w", padx=(10, 0))

        ttk.Label(form, text="奖品设置").grid(row=2, column=0, sticky="nw",
                                           pady=(8, 5), padx=(0, 12))
        prize_panel = ttk.Frame(form)
        prize_panel.grid(row=2, column=1, columnspan=2, sticky="ew", pady=(8, 0))
        prize_panel.columnconfigure(0, weight=1)

        header = ttk.Frame(prize_panel)
        header.grid(row=0, column=0, columnspan=2, sticky="ew")
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text="奖品名称", foreground="#555555").grid(row=0, column=0, sticky="w")
        ttk.Label(header, text="数量", foreground="#555555").grid(row=0, column=1, sticky="w", padx=(8, 0))
        ttk.Label(header, text="候选倍率", foreground="#555555").grid(row=0, column=2, sticky="w", padx=(8, 0))

        style_bg = ttk.Style().lookup("TFrame", "background") or "#f0f0f0"
        self.prize_canvas = tk.Canvas(prize_panel, height=92, highlightthickness=0, bg=style_bg)
        self.prize_canvas.grid(row=1, column=0, sticky="ew", pady=(2, 0))
        vs = ttk.Scrollbar(prize_panel, orient="vertical", command=self.prize_canvas.yview)
        vs.grid(row=1, column=1, sticky="ns")
        self.prize_canvas.configure(yscrollcommand=vs.set)
        self.prize_list = ttk.Frame(self.prize_canvas)
        self._prize_window = self.prize_canvas.create_window((0, 0), window=self.prize_list, anchor="nw")
        self.prize_list.bind("<Configure>", lambda e: self.prize_canvas.configure(
            scrollregion=self.prize_canvas.bbox("all")))
        self.prize_canvas.bind("<Configure>", lambda e: self.prize_canvas.itemconfigure(
            self._prize_window, width=e.width))
        self.prize_canvas.bind("<MouseWheel>", self._on_prize_wheel)
        self.prize_list.bind("<MouseWheel>", self._on_prize_wheel)
        self.prize_rows = []

        add_row = ttk.Frame(prize_panel)
        add_row.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 2))
        self.btn_add_prize = ttk.Button(add_row, text="＋ 添加奖品",
                                        command=lambda: self._add_prize_row())
        self.btn_add_prize.pack(side="left")
        ttk.Label(add_row, text="每种奖品可单独设置数量与候选倍率",
                  foreground="#777777").pack(side="left", padx=(10, 0))

        # Cookie 与高级设置
        auth = ttk.LabelFrame(outer, text=" 登录凭证与高级设置 ", padding=(14, 8, 14, 10))
        auth.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        auth.columnconfigure(1, weight=1)

        ttk.Label(auth, text="Cookie (SUB)").grid(row=0, column=0, sticky="w",
                                               pady=5, padx=(0, 12))
        self.cookie_var = tk.StringVar()
        self.cookie_entry = ttk.Entry(auth, textvariable=self.cookie_var, show="*")
        self.cookie_entry.grid(row=0, column=1, sticky="ew", pady=5)
        self.show_cookie = tk.BooleanVar(value=False)
        ttk.Checkbutton(auth, text="显示", variable=self.show_cookie,
                        command=self._toggle_cookie).grid(row=0, column=2, padx=(8, 0))
        ttk.Label(auth, text="来自 weibo.com 的登录凭证；已保存过可保持不动。",
                  foreground="#777777").grid(row=1, column=1, columnspan=2, sticky="w")

        ttk.Label(auth, text="随机种子（可选）").grid(row=2, column=0, sticky="w",
                                               pady=(8, 5), padx=(0, 12))
        self.seed_var = tk.StringVar()
        ttk.Entry(auth, textvariable=self.seed_var).grid(row=2, column=1, sticky="ew",
                                                         pady=(8, 5))
        ttk.Label(auth, text="留空自动生成，结果记录在 抽签记录.json",
                  foreground="#777777").grid(row=2, column=2, sticky="w", padx=(10, 0),
                                             pady=(8, 5))

        # 按钮
        actions = ttk.Frame(outer)
        actions.grid(row=3, column=0, sticky="ew", pady=(2, 8))
        self.btn_run = tk.Button(actions, text="开始抓取并抽签",
                                 command=self._on_run, bg="#ff8200", fg="white",
                                 activebackground="#e07000", activeforeground="white",
                                 relief="flat", font=(FONT, 10, "bold"),
                                 padx=20, pady=8, cursor="hand2")
        self.btn_run.pack(side="left")
        self.btn_redraw = ttk.Button(actions, text="用上次数据重新抽签",
                                     command=self._on_redraw)
        self.btn_redraw.pack(side="left", padx=(10, 0))
        self.btn_check = ttk.Button(actions, text="打开关注核对清单",
                                    command=self._open_checklist)
        self.btn_check.pack(side="left", padx=(10, 0))
        self.btn_open = ttk.Button(actions, text="打开输出文件夹",
                                   command=self._open_outdir)
        self.btn_open.pack(side="right")
        self.buttons = [self.btn_run, self.btn_redraw, self.btn_check, self.btn_open]

        # 状态
        status = ttk.Frame(outer)
        status.grid(row=4, column=0, sticky="ew", pady=(0, 6))
        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(status, textvariable=self.status_var).pack(side="left")
        self.progress = ttk.Progressbar(status, mode="indeterminate", length=180)
        self.progress.pack(side="right")

        # 运行日志
        log_frame = ttk.LabelFrame(outer, text=" 运行日志 ", padding=(8, 6, 8, 8))
        log_frame.grid(row=5, column=0, sticky="nsew", pady=(0, 8))
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)
        outer.rowconfigure(5, weight=1)
        self.log = scrolledtext.ScrolledText(log_frame, height=10, wrap="word",
                                             state="disabled", relief="flat",
                                             bg="#1e1e1e", fg="#e6e6e6",
                                             insertbackground="#e6e6e6",
                                             font=("Consolas", 10))
        self.log.grid(row=0, column=0, sticky="nsew")

        # 候选名单
        res_frame = ttk.LabelFrame(outer, text=" 候选名单（点「踢出」自动补抽；双击打开主页） ",
                                   padding=(8, 6, 8, 8))
        res_frame.grid(row=6, column=0, sticky="nsew")
        res_frame.columnconfigure(0, weight=1)
        res_frame.rowconfigure(1, weight=1)

        head_frame = ttk.Frame(res_frame)
        head_frame.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 2))
        self._setup_cand_columns(head_frame)
        for name, col in (("序号", 0), ("奖品", 1), ("顺位", 2), ("昵称", 3),
                          ("uid", 4), ("筛选建议", 5), ("操作", 6)):
            ttk.Label(head_frame, text=name, foreground="#555555").grid(
                row=0, column=col, sticky="w" if col == 3 else "ew")

        self.cand_canvas = tk.Canvas(res_frame, height=160, highlightthickness=0, bg=style_bg)
        self.cand_canvas.grid(row=1, column=0, sticky="nsew")
        vs2 = ttk.Scrollbar(res_frame, orient="vertical", command=self.cand_canvas.yview)
        vs2.grid(row=1, column=1, sticky="ns")
        self.cand_canvas.configure(yscrollcommand=vs2.set)
        self.cand_list = ttk.Frame(self.cand_canvas)
        self._cand_window = self.cand_canvas.create_window((0, 0), window=self.cand_list, anchor="nw")
        self.cand_list.bind("<Configure>", lambda e: self.cand_canvas.configure(
            scrollregion=self.cand_canvas.bbox("all")))
        self.cand_canvas.bind("<Configure>", lambda e: self.cand_canvas.itemconfigure(
            self._cand_window, width=e.width))
        self.cand_canvas.bind("<MouseWheel>", self._on_cand_wheel)
        self.cand_list.bind("<MouseWheel>", self._on_cand_wheel)
        self.cand_row_widgets = []

    def _toggle_cookie(self):
        self.cookie_entry.configure(show="" if self.show_cookie.get() else "*")

    def _on_prize_wheel(self, event):
        try:
            self.prize_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except Exception:
            pass

    def _setup_cand_columns(self, frame):
        frame.columnconfigure(0, minsize=44)
        frame.columnconfigure(1, minsize=110)
        frame.columnconfigure(2, minsize=50)
        frame.columnconfigure(3, weight=1, minsize=170)
        frame.columnconfigure(4, minsize=100)
        frame.columnconfigure(5, minsize=78)
        frame.columnconfigure(6, minsize=66)

    def _on_cand_wheel(self, event):
        try:
            self.cand_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except Exception:
            pass

    def _open_profile(self, uid):
        uid = str(uid)
        if uid.isdigit():
            webbrowser.open("https://weibo.com/u/%s" % uid)

    def _update_prize_buttons(self):
        only_one = len(self.prize_rows) <= 1
        for row in self.prize_rows:
            row.del_btn.configure(state="disabled" if only_one else "normal")

    def _add_prize_row(self, name="", quantity=1, multiplier=3):
        row = PrizeRow(self, self.prize_list, name, quantity, multiplier)
        self.prize_rows.append(row)
        self._update_prize_buttons()
        self.prize_list.update_idletasks()
        self.prize_canvas.configure(scrollregion=self.prize_canvas.bbox("all"))
        self.prize_canvas.yview_moveto(1.0)
        return row

    def _remove_prize_row(self, row):
        if len(self.prize_rows) <= 1:
            return
        try:
            row.frame.destroy()
        except Exception:
            pass
        if row in self.prize_rows:
            self.prize_rows.remove(row)
        self._update_prize_buttons()
        self.prize_list.update_idletasks()
        self.prize_canvas.configure(scrollregion=self.prize_canvas.bbox("all"))

    def _load_fields(self):
        cfg = self.cfg
        self.url_var.set(cfg.get("url", ""))
        self.target_var.set(str(cfg.get("target_uid") or cfg.get("target_name") or ""))
        self.seed_var.set(cfg.get("seed", ""))
        self.cookie_var.set(cfg.get("cookie", ""))

        for row in list(self.prize_rows):
            try:
                row.frame.destroy()
            except Exception:
                pass
        self.prize_rows.clear()
        prizes = cfg.get("prizes")
        if not isinstance(prizes, list) or not prizes:
            prizes = [{
                "name": cfg.get("prize_name", ""),
                "quantity": cfg.get("winners", 1) or 1,
                "multiplier": cfg.get("candidate_multiplier", 3) or 3,
            }]
        for p in prizes:
            if isinstance(p, dict):
                self._add_prize_row(p.get("name", ""), p.get("quantity", 1),
                                    p.get("multiplier", 3))
        if not self.prize_rows:
            self._add_prize_row()

    # ------------------------------------------------------------- 日志/状态 #
    def _append_log(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.configure(state="disabled")

    def _set_busy(self, busy):
        self.busy = busy
        state = tk.DISABLED if busy else tk.NORMAL
        for b in self.buttons:
            try:
                b.configure(state=state)
            except Exception:
                pass
        for item in getattr(self, "cand_row_widgets", []):
            try:
                item["btn"].configure(state=state)
            except Exception:
                pass
        if busy:
            self.progress.start(12)
        else:
            self.progress.stop()

    def _poll(self):
        try:
            while True:
                kind, *payload = self.q.get_nowait()
                if kind == "log":
                    self._append_log(payload[0])
                elif kind == "status":
                    self.status_var.set(payload[0])
                elif kind == "done":
                    self._on_done(*payload)
                elif kind == "kick_done":
                    self._on_kick_done(*payload)
                elif kind == "error":
                    msg = str(payload[0]).strip()
                    self._append_log("\n[出错] %s\n" % msg)
                    messagebox.showerror("运行出错", msg[:1500])
                elif kind == "idle":
                    self._set_busy(False)
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    # ----------------------------------------------------------------- 运行 #
    def _collect_cfg(self):
        cfg = json.loads(json.dumps(self.cfg))
        url = self.url_var.get().strip()
        if not url:
            messagebox.showwarning("缺少信息", "请填写抽奖微博链接。")
            return None
        prizes = []
        for idx, row in enumerate(self.prize_rows, 1):
            pname = row.name_var.get().strip()
            if not pname:
                messagebox.showwarning("缺少信息", "第 %d 个奖品还没填名称。" % idx)
                return None
            try:
                qty = int(row.qty_var.get().strip())
                mult = int(row.mult_var.get().strip())
            except ValueError:
                messagebox.showwarning("格式不对", "第 %d 个奖品的数量和候选倍率必须是整数。" % idx)
                return None
            if qty < 1 or mult < 1:
                messagebox.showwarning("格式不对", "第 %d 个奖品的数量和候选倍率都必须 ≥ 1。" % idx)
                return None
            prizes.append({"name": pname, "quantity": qty, "multiplier": mult})
        if not prizes:
            messagebox.showwarning("缺少信息", "请至少添加一个奖品。")
            return None

        target = self.target_var.get().strip().lstrip("@")
        if target.isdigit():
            if str(cfg.get("target_uid") or "") != target:
                cfg["target_name"] = ""
            cfg["target_uid"] = target
        elif "weibo.com" in target or "weibo.cn" in target:
            uid = core.extract_profile_uid(target)
            if not uid:
                messagebox.showwarning(
                    "无法识别账号",
                    "「必须关注的账号」请填数字 uid、昵称，\n"
                    "或主页链接（weibo.com/u/数字）。")
                return None
            cfg["target_uid"] = uid
            cfg["target_name"] = ""
        else:
            cfg["target_uid"] = ""
            cfg["target_name"] = target

        cookie = self.cookie_var.get().strip()
        if cookie:
            cfg["cookie"] = cookie
        if not cfg.get("cookie"):
            messagebox.showwarning(
                "缺少 Cookie",
                "请填写 Cookie（SUB）。\n"
                "取法：Chrome 打开 weibo.com 并登录 → F12 → Application\n"
                "→ Cookies → https://weibo.com → 复制 SUB 的值。")
            return None

        cfg["url"] = url
        cfg["prizes"] = prizes
        cfg["prize_name"] = "、".join(p["name"] for p in prizes)
        cfg["winners"] = sum(p["quantity"] for p in prizes)
        cfg["candidate_multiplier"] = prizes[0]["multiplier"]
        cfg["seed"] = self.seed_var.get().strip()
        return cfg

    def _save_config(self, cfg):
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)

    def _start(self, refetch):
        if self.busy:
            return
        cfg = self._collect_cfg()
        if cfg is None:
            return
        if not refetch:
            if not self.last_outdir or not os.path.exists(
                    os.path.join(self.last_outdir, "raw_reposts.json")):
                messagebox.showwarning("没有数据", "还没有可复用的抓取数据，请先点「开始抓取并抽签」。")
                return
            if not messagebox.askyesno(
                    "重新抽签",
                    "会用当前设置在上次的数据上重新筛选并抽签，\n"
                    "上次的候选名单和抽签记录将被覆盖。继续吗？"):
                return
        try:
            self._save_config(cfg)
        except Exception as e:
            messagebox.showerror("保存配置失败", str(e))
            return
        self.cfg = cfg
        self._set_busy(True)
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        self.status_var.set("正在抓取并抽签，请稍候…" if refetch else "正在重新筛选抽签…")
        self._append_log("开始执行，配置已保存到 config.json\n\n")
        threading.Thread(target=self._worker, args=(cfg, refetch), daemon=True).start()

    def _on_run(self):
        self._start(True)

    def _on_redraw(self):
        self._start(False)

    def _worker(self, cfg, refetch):
        writer = QueueWriter(self.q)
        old_out, old_err = sys.stdout, sys.stderr
        sys.stdout = writer
        sys.stderr = writer
        try:
            # 昵称 -> uid
            if not cfg.get("target_uid") and cfg.get("target_name"):
                self.q.put(("status", "正在解析关注账号昵称…"))
                uid = core.resolve_uid_by_name(cfg["target_name"], cfg)
                if uid:
                    cfg["target_uid"] = uid
                    self._save_config(cfg)
                    print("已解析「%s」→ uid %s" % (cfg["target_name"], uid))
                else:
                    print("⚠ 没查到昵称对应的 uid，关注核对清单里将只显示昵称。")

            if refetch:
                outdir = core.make_outdir(OUT_BASE)
                core.cmd_fetch(cfg, outdir)
            else:
                outdir = self.last_outdir
                print("复用数据目录：%s" % outdir)

            picked, record = core.cmd_draw(cfg, outdir, cfg.get("seed") or None)
            core.cmd_check(cfg, outdir)
            self.q.put(("done", outdir, picked, record))
        except SystemExit as e:
            msg = e.code if isinstance(e.code, str) else (
                "程序提前退出（exit code=%s）。详情见上方日志。" % e.code)
            self.q.put(("error", str(msg)))
        except Exception:
            self.q.put(("error", traceback.format_exc()))
        finally:
            sys.stdout = old_out
            sys.stderr = old_err
            self.q.put(("idle", None))

    # ------------------------------------------------------------- 结果展示 #
    def _on_done(self, outdir, picked, record):
        self.last_outdir = outdir
        self.cfg = core.load_config(CONFIG_PATH)
        self._load_results(outdir)
        seed = record.get("随机种子", "")
        prize_list = record.get("奖品列表") or []
        if prize_list:
            summary = "、".join(
                "%s × %d" % (p.get("奖品名称") or p.get("name", ""),
                             p.get("数量") or p.get("quantity", 0))
                for p in prize_list)
            detail = "\n".join(
                "  · %s × %d（候选倍率 %d）"
                % (p.get("奖品名称") or p.get("name", ""),
                   p.get("数量") or p.get("quantity", 0),
                   p.get("候选倍率") or p.get("multiplier", 1))
                for p in prize_list)
        else:
            summary = "%s × %d" % (record.get("奖品名称") or "未命名",
                                   record.get("奖品数量", 0))
            detail = "  · " + summary
        self.status_var.set("完成：%s，合格池 %d 人，候选 %d 人"
                            % (summary, record.get("合格池人数", 0), len(picked)))
        self._append_log("\n✔ 抽签完成。结果目录：%s\n" % outdir)
        messagebox.showinfo(
            "抽签完成",
            "奖品：\n%s\n\n合格池：%d 人\n候选：%d 人\n\n"
            "随机种子：%s\n\n"
            "结果已保存到：\n%s\n\n"
            "下一步：在下方候选名单里双击打开主页，核对是否关注。"
            % (detail, record.get("合格池人数", 0), len(picked), seed, outdir))

    def _clear_candidates(self):
        for w in self.cand_list.winfo_children():
            try:
                w.destroy()
            except Exception:
                pass
        self.cand_row_widgets = []
        try:
            self.cand_canvas.configure(scrollregion=self.cand_canvas.bbox("all"))
        except Exception:
            pass

    def _add_candidate_row(self, r):
        uid = str(r.get("uid", ""))
        row_frame = ttk.Frame(self.cand_list)
        row_frame.pack(fill="x", pady=1)
        self._setup_cand_columns(row_frame)
        values = [r.get("候选序号", ""), r.get("奖品名称", ""),
                  r.get("该奖品候选顺位", ""), r.get("昵称", ""),
                  uid, r.get("建议", "")]
        for col, val in enumerate(values):
            lbl = ttk.Label(row_frame, text=str(val),
                            anchor="w" if col == 3 else "center")
            lbl.grid(row=0, column=col, sticky="ew", padx=(2, 4))
            lbl.bind("<Double-1>", lambda e, u=uid: self._open_profile(u))
        btn = tk.Button(row_frame, text="踢出",
                        command=lambda u=uid, pn=r.get("奖品名称", ""): self._on_kick(u, pn),
                        bg="#e5534b", fg="white", activebackground="#c94039",
                        activeforeground="white", relief="flat",
                        font=(FONT, 9), padx=8, pady=2, cursor="hand2")
        btn.grid(row=0, column=6, padx=(4, 2))
        btn.configure(state=tk.DISABLED if self.busy else tk.NORMAL)
        self.cand_row_widgets.append({"uid": uid, "btn": btn, "frame": row_frame})

    def _load_results(self, outdir):
        self._clear_candidates()
        p = os.path.join(outdir, "候选名单.csv")
        if not os.path.exists(p):
            return
        try:
            with open(p, "r", encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
        except Exception:
            return
        for r in rows:
            self._add_candidate_row(r)
        self.cand_list.update_idletasks()
        self.cand_canvas.configure(scrollregion=self.cand_canvas.bbox("all"))

    def _on_kick(self, uid, prize_name=""):
        if self.busy:
            return
        if not self.last_outdir:
            messagebox.showinfo("还没有结果", "请先运行一次抽签。")
            return
        cfg = json.loads(json.dumps(self.cfg))
        self._set_busy(True)
        self.status_var.set("正在踢出并补抽…")
        self._append_log("\n[踢出] uid=%s，奖品=%s\n" % (uid, prize_name))
        threading.Thread(target=self._kick_worker,
                         args=(cfg, self.last_outdir, uid, prize_name),
                         daemon=True).start()

    def _kick_worker(self, cfg, outdir, uid, prize_name):
        writer = QueueWriter(self.q)
        old_out, old_err = sys.stdout, sys.stderr
        sys.stdout = writer
        sys.stderr = writer
        try:
            record, picked, removed, replacements = core.kick_candidate(
                cfg, outdir, uid, prize_name or None)
            self.q.put(("kick_done", outdir, record, picked, removed, replacements))
        except SystemExit as e:
            msg = e.code if isinstance(e.code, str) else (
                "程序提前退出（exit code=%s）。" % e.code)
            self.q.put(("error", str(msg)))
        except Exception:
            self.q.put(("error", traceback.format_exc()))
        finally:
            sys.stdout = old_out
            sys.stderr = old_err
            self.q.put(("idle", None))

    def _on_kick_done(self, outdir, record, picked, removed, replacements):
        self.last_outdir = outdir
        self._load_results(outdir)
        rname = removed.get("昵称") or removed.get("uid") or ""
        if replacements:
            rep = "、".join(x.get("昵称") or x.get("uid") for x in replacements)
            self.status_var.set("已踢出 %s，补抽：%s" % (rname, rep))
            self._append_log("已踢出 %s；补抽 %d 位：%s\n" % (rname, len(replacements), rep))
        else:
            self.status_var.set("已踢出 %s，合格池已无人可补抽" % rname)
            self._append_log("已踢出 %s；合格池已无人可补抽。\n" % rname)
            messagebox.showwarning(
                "无法补抽",
                "已踢出 %s，但合格池里已经没有其他可用候选人了。\n"
                "当前候选数少于目标数，可手动核对剩余候选。" % rname)

    def _open_checklist(self):
        if not self.last_outdir:
            messagebox.showinfo("还没有结果", "请先运行一次抽签。")
            return
        p = os.path.join(self.last_outdir, "关注核对清单.csv")
        if not os.path.exists(p):
            try:
                cfg = self._collect_cfg() or self.cfg
                core.cmd_check(cfg, self.last_outdir)
            except SystemExit as e:
                messagebox.showwarning("生成失败", str(e))
                return
            except Exception as e:
                messagebox.showerror("生成失败", str(e))
                return
        open_path(p)

    def _open_outdir(self):
        if not self.last_outdir:
            os.makedirs(OUT_BASE, exist_ok=True)
            open_path(OUT_BASE)
        else:
            open_path(self.last_outdir)

    # ----------------------------------------------------------------- 关闭 #
    def _on_close(self):
        if self.busy and not messagebox.askyesno(
                "正在运行", "任务还在运行，确定要关闭窗口吗？"):
            return
        self.root.destroy()

    def _on_tk_error(self, exc, val, tb):
        msg = "".join(traceback.format_exception(exc, val, tb))
        try:
            self._append_log("\n[界面错误] %s\n" % msg)
        except Exception:
            pass
        messagebox.showerror("界面错误", msg[:1500])


def main():
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        err = traceback.format_exc()
        try:
            with open(os.path.join(APP_DIR, "界面错误.log"), "w", encoding="utf-8") as f:
                f.write(err)
        except Exception:
            pass
        try:
            r = tk.Tk()
            r.withdraw()
            messagebox.showerror("微博转发抽奖助手 - 启动失败", err[-1500:])
            r.destroy()
        except Exception:
            pass
        raise
