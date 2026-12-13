# -*- coding: utf-8 -*-
"""
数字组合游戏（24点）图形界面

功能：
  - 随机出题（保证有解）
  - 查看本题全部解法（本地求解器）
  - 让 AI（大模型）来玩，多轮尝试带过程展示

用法：
  python ui.py
"""

import os
import queue
import random
import re
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
from fractions import Fraction
from pathlib import Path

from call_log import CallLogger
from number_game import solve_all, has_solution, random_numbers
from ai_play import play_round
from llm_request import unique_models
from llm_request import chat, load_env  # chat: noqa: F401  提前触发 .env 配置检查
from question_bank import (load_bank, save_bank, add_question, remove_question,
                           question_text, random_questions, export_bank,
                           import_bank, BANK_FILE)
from batch_test import run_batch, summarize
from report import make_report

FONT = ("Microsoft YaHei", 10)
FONT_BOLD = ("Microsoft YaHei", 10, "bold")
FONT_NUM = ("Consolas", 22, "bold")
COLOR_BG = "#f4f6fa"
COLOR_CARD = "#ffffff"
COLOR_PRIMARY = "#4a6cf7"

# 内置兜底模型列表：.env 未配置 LLM_MODELS 时使用
MODELS = [
    "doubao-seed-evolving",
    "doubao-seed-2.1-pro",
    "doubao-seed-2.1-lite",
    "doubao-seed-2.0-mini",
    "kimi-k3.1-pro",
    "deepseek-v4.1-flash",
    "glm-5.3",
    "glm-5.3-flash",
    "deepseek-v4-flash",
    "deepseek-v4-pro",
    "kimi-k2.8-preview",
    "minimax-m4",
    "glm-5.4",
]


def load_model_list():
    """读取 .env 的 LLM_MODELS（逗号分隔）作为模型列表；未配置则用内置列表。
    每次调用都重新读文件，编辑 .env 后无需重启即可生效。"""
    loaded = load_env()  # 返回 .env 解析结果（每次重读文件）
    raw = (loaded.get("LLM_MODELS") or os.environ.get("LLM_MODELS") or "").strip()
    if not raw:
        return list(MODELS)
    models = [m.strip() for m in re.split(r"[,，;；]", raw) if m.strip()]
    return unique_models(models or MODELS)


class App:
    def __init__(self, root):
        self.root = root
        self.root.title("数字组合游戏 · 24点")
        self.root.geometry("900x980")
        self.root.minsize(820, 880)
        self.root.configure(bg=COLOR_BG)

        self.numbers = []
        self.ai_running = False
        self.solving = False
        self.batch_running = False
        # 每次模型调用自动落盘：单局 AI 与批量测试都写入同一份会话日志
        log_dir = Path(__file__).resolve().parent.parent / "outputs" / "logs"
        stamp = time.strftime("%Y%m%d_%H%M%S")
        self.call_run_tag = f"ui_{stamp}"
        self.call_log = CallLogger(log_dir / f"play_calls_{stamp}.jsonl")
        # 题库：首次启动且无题库文件时，预置几道经典题方便一键测试
        self.bank = load_bank()
        if not self.bank and not BANK_FILE.exists():
            self.bank = [
                {"numbers": [3, 8, 8, 3], "target": "24", "note": "经典难题"},
                {"numbers": [1, 5, 5, 5], "target": "24", "note": "经典难题"},
                {"numbers": [4, 4, 10, 10], "target": "24", "note": ""},
            ]
            save_bank(self.bank)
        # 工作线程通过队列把 UI 更新回调交给主线程执行（tkinter 线程安全做法）
        self._queue = queue.Queue()
        self.root.after(50, self._drain_queue)

        self._build_settings()
        self._build_numbers()
        self._build_bank()
        self._build_batch()
        self._build_solutions()
        self._build_ai()
        self._build_thinking()
        self._build_status()
        self._refresh_bank_list()

        self.set_numbers([random.randint(1, 12) for _ in range(4)])

    # ------------------------------------------------ 面板构建
    def _card(self, parent, **pack):
        frame = tk.Frame(parent, bg=COLOR_CARD, bd=0,
                         highlightthickness=1, highlightbackground="#e2e6ef")
        frame.pack(fill="x", padx=12, pady=6, **pack)
        inner = tk.Frame(frame, bg=COLOR_CARD)
        inner.pack(fill="both", expand=True, padx=12, pady=10)
        return inner

    def _build_settings(self):
        bar = self._card(self.root)
        ttk.Label(bar, text="个数", font=FONT).grid(row=0, column=0, padx=(0, 4))
        self.count_var = tk.StringVar(value="4")
        ttk.Spinbox(bar, from_=3, to=6, width=4, textvariable=self.count_var,
                    font=FONT).grid(row=0, column=1, padx=(0, 12))

        ttk.Label(bar, text="范围", font=FONT).grid(row=0, column=2, padx=(0, 4))
        self.rng_var = tk.StringVar(value="1-12")
        ttk.Entry(bar, width=7, textvariable=self.rng_var,
                  font=FONT).grid(row=0, column=3, padx=(0, 12))

        ttk.Label(bar, text="目标", font=FONT).grid(row=0, column=4, padx=(0, 4))
        self.target_var = tk.StringVar(value="24")
        ttk.Entry(bar, width=6, textvariable=self.target_var,
                  font=FONT).grid(row=0, column=5, padx=(0, 16))

        self.gen_btn = ttk.Button(bar, text="🎲 随机出题（保证有解）", command=self.on_random,
                                  style="Primary.TButton")
        self.gen_btn.grid(row=0, column=6, padx=(0, 12))

        ttk.Label(bar, text="模型", font=FONT).grid(row=0, column=7, padx=(0, 4))
        self.model_var = tk.StringVar()
        models = load_model_list()
        self.model_box = ttk.Combobox(bar, textvariable=self.model_var, values=models,
                                      width=20, state="readonly", font=FONT)
        self.model_box.grid(row=0, column=8)
        # 默认选 .env 里配置的模型；不在列表中则选第一个
        default_model = os.environ.get("LLM_MODEL", "").strip()
        self.model_box.set(default_model if default_model in models else models[0])

        bar.columnconfigure(9, weight=1)

    def _build_numbers(self):
        bar = self._card(self.root)
        ttk.Label(bar, text="本题数字", font=FONT_BOLD,
                  background=COLOR_CARD).pack(anchor="w")
        self.num_frame = tk.Frame(bar, bg=COLOR_CARD)
        self.num_frame.pack(fill="x", pady=6)
        self.target_label = ttk.Label(bar, text="", font=FONT_BOLD)
        self.target_label.pack(anchor="w")

    # ------------------------------------------------ 题库管理
    def _build_bank(self):
        bar = self._card(self.root)
        head = tk.Frame(bar, bg=COLOR_CARD)
        head.pack(fill="x")
        ttk.Label(head, text="题库", font=FONT_BOLD,
                  background=COLOR_CARD).pack(side="left")
        self.bank_count_label = ttk.Label(head, text="", font=FONT,
                                          background=COLOR_CARD, foreground="#888")
        self.bank_count_label.pack(side="right")

        add_row = tk.Frame(bar, bg=COLOR_CARD)
        add_row.pack(fill="x", pady=(6, 0))
        ttk.Label(add_row, text="数字", font=FONT).pack(side="left")
        self.bank_nums_var = tk.StringVar()
        ttk.Entry(add_row, width=14, textvariable=self.bank_nums_var,
                  font=FONT).pack(side="left", padx=(4, 10))
        ttk.Label(add_row, text="目标", font=FONT).pack(side="left")
        self.bank_target_var = tk.StringVar(value="24")
        ttk.Entry(add_row, width=6, textvariable=self.bank_target_var,
                  font=FONT).pack(side="left", padx=(4, 12))
        ttk.Button(add_row, text="➕ 添加单题", command=self.on_bank_add,
                   style="Primary.TButton").pack(side="left", padx=(0, 8))
        ttk.Button(add_row, text="🎲 随机加 5 题",
                   command=self.on_bank_random).pack(side="left")

        btn_row = tk.Frame(bar, bg=COLOR_CARD)
        btn_row.pack(fill="x", pady=4)
        ttk.Button(btn_row, text="删除选中", command=self.on_bank_delete
                   ).pack(side="left", padx=(0, 6))
        ttk.Button(btn_row, text="清空", command=self.on_bank_clear
                   ).pack(side="left", padx=(0, 6))
        ttk.Button(btn_row, text="导入 JSON", command=self.on_bank_import
                   ).pack(side="left", padx=(0, 6))
        ttk.Button(btn_row, text="导出 JSON", command=self.on_bank_export
                   ).pack(side="left")

        list_frame = tk.Frame(bar, bg=COLOR_CARD)
        list_frame.pack(fill="x", pady=(2, 0))
        self.bank_list = tk.Listbox(list_frame, height=5, font=("Consolas", 10),
                                    bg="#fafbfe", relief="flat",
                                    highlightthickness=1,
                                    highlightbackground="#e2e6ef")
        bank_scroll = ttk.Scrollbar(list_frame, command=self.bank_list.yview)
        self.bank_list.configure(yscrollcommand=bank_scroll.set)
        self.bank_list.pack(side="left", fill="both", expand=True)
        bank_scroll.pack(side="right", fill="y")

    def _refresh_bank_list(self):
        self.bank_list.delete(0, "end")
        for i, q in enumerate(self.bank, 1):
            self.bank_list.insert("end", f"{i}. {question_text(q)}")
        self.bank_count_label.configure(
            text=f"共 {len(self.bank)} 题 · {BANK_FILE.name}")

    def on_bank_add(self):
        ok, msg = add_question(self.bank, self.bank_nums_var.get(),
                               self.bank_target_var.get())
        if not ok:
            messagebox.showerror("错误", msg)
            return
        save_bank(self.bank)
        self.bank_nums_var.set("")
        self._refresh_bank_list()
        self._set_status(msg)

    def on_bank_random(self):
        try:
            n = int(self.count_var.get())
            lo, hi = map(int, self.rng_var.get().split("-"))
            target = self._get_target()
            if target is None:
                return
            target = str(target)
        except Exception:
            messagebox.showerror("错误", "请先在顶部设置有效的个数、范围和目标")
            return
        made = random_questions(5, n, f"{lo}-{hi}", target, existing=self.bank)
        if not made:
            messagebox.showwarning("提示", "该设置下很难生成有解的题，请调整范围")
            return
        self.bank.extend(made)
        save_bank(self.bank)
        self._refresh_bank_list()
        self._set_status(f"已随机添加 {len(made)} 道有解的题")

    def on_bank_delete(self):
        sel = self.bank_list.curselection()
        if not sel:
            messagebox.showinfo("提示", "请先在列表中选中要删除的题")
            return
        for index in sorted(sel, reverse=True):
            ok, msg = remove_question(self.bank, index)
            if ok:
                self._set_status(msg)
        save_bank(self.bank)
        self._refresh_bank_list()

    def on_bank_clear(self):
        if self.bank and messagebox.askyesno("确认", f"确定清空全部 {len(self.bank)} 道题？"):
            self.bank = []
            save_bank(self.bank)
            self._refresh_bank_list()
            self._set_status("题库已清空")

    def on_bank_export(self):
        if not self.bank:
            messagebox.showinfo("提示", "题库为空，先添加几道题吧")
            return
        path = filedialog.asksaveasfilename(
            title="导出题库", defaultextension=".json",
            initialfile="question_bank.json",
            filetypes=[("题库 JSON", "*.json")])
        if path:
            export_bank(self.bank, path)
            self._set_status(f"题库已导出：{path}")

    def on_bank_import(self):
        path = filedialog.askopenfilename(
            title="导入题库", filetypes=[("题库 JSON", "*.json"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            added, total, skipped = import_bank(path, self.bank)
        except Exception as e:
            messagebox.showerror("错误", f"导入失败：{e}")
            return
        save_bank(self.bank)
        self._refresh_bank_list()
        msg = f"导入完成：新增 {added} 题，现有 {total} 题" + (f"（{skipped}）" if skipped else "")
        self._set_status(msg)
        messagebox.showinfo("导入题库", msg)

    # ------------------------------------------------ 批量测试
    def _build_batch(self):
        bar = self._card(self.root)
        head = tk.Frame(bar, bg=COLOR_CARD)
        head.pack(fill="x")
        ttk.Label(head, text="批量测试（题库 × 多模型）", font=FONT_BOLD,
                  background=COLOR_CARD).pack(side="left")
        self.batch_btn = ttk.Button(head, text="🚀 一键测试", command=self.on_batch_test,
                                    style="Primary.TButton")
        self.batch_btn.pack(side="right")
        self.parallel_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(head, text="并行测试（多线程）",
                        variable=self.parallel_var).pack(side="right", padx=(0, 10))
        ttk.Label(head, text="每题尝试次数", font=FONT).pack(side="right", padx=(0, 2))
        self.batch_attempts_var = tk.StringVar(value="3")
        ttk.Spinbox(head, from_=1, to=10, width=3,
                    textvariable=self.batch_attempts_var,
                    font=FONT).pack(side="right")

        sel_row = tk.Frame(bar, bg=COLOR_CARD)
        sel_row.pack(fill="x", pady=(6, 0))
        ttk.Label(sel_row, text="参测模型（可多选）", font=FONT,
                  background=COLOR_CARD).pack(side="left")
        ttk.Button(sel_row, text="全选", width=6,
                   command=lambda: self._select_all_models(True)).pack(side="left", padx=(8, 4))
        ttk.Button(sel_row, text="全不选", width=7,
                   command=lambda: self._select_all_models(False)).pack(side="left")

        model_frame = tk.Frame(bar, bg=COLOR_CARD)
        model_frame.pack(fill="x", pady=(2, 0))
        self.model_list = tk.Listbox(model_frame, height=4, font=("Consolas", 10),
                                     selectmode="extended", exportselection=False,
                                     bg="#fafbfe", relief="flat",
                                     highlightthickness=1,
                                     highlightbackground="#e2e6ef")
        model_scroll = ttk.Scrollbar(model_frame, command=self.model_list.yview)
        self.model_list.configure(yscrollcommand=model_scroll.set)
        self.model_list.pack(side="left", fill="both", expand=True)
        model_scroll.pack(side="right", fill="y")
        self._reload_model_list()
        self._select_all_models(True)

        self.batch_text = tk.Text(bar, height=4, font=("Consolas", 9), wrap="word",
                                  state="disabled", bg="#fafbfe", relief="flat")
        self.batch_text.pack(fill="both", expand=True, pady=(6, 0))

    def _reload_model_list(self):
        """重读 .env 的模型列表填充多选框。"""
        models = load_model_list()
        self.model_list.delete(0, "end")
        for m in models:
            self.model_list.insert("end", m)
        return models

    def _select_all_models(self, select):
        self.model_list.select_clear(0, "end")
        if select:
            self.model_list.select_set(0, "end")

    def on_batch_test(self):
        if self.batch_running:
            return
        if not self.bank:
            messagebox.showinfo("提示", "题库为空，请先添加题目")
            return
        sel = sorted(self.model_list.curselection())
        if not sel:
            messagebox.showinfo("提示", "请先选择至少一个参测模型（或点“全选”）")
            return
        models = [self.model_list.get(i) for i in sel]
        try:
            max_attempts = int(self.batch_attempts_var.get())
            assert max_attempts >= 1
        except Exception:
            messagebox.showerror("错误", "每题尝试次数须为正整数")
            return
        raw = self.max_tokens_var.get().strip()  # 与单局 AI 挑战共用输出上限设置
        if raw and not raw.isdigit():
            messagebox.showerror("错误", "输出上限须为非负整数（留空用配置，0 表示不限）")
            return
        max_tokens = int(raw) if raw else None
        thinking = "enabled" if self.thinking_var.get() else "disabled"

        self.batch_running = True
        self.batch_btn.configure(state="disabled")
        self.batch_text.configure(state="normal")
        self.batch_text.delete("1.0", "end")
        self.batch_text.configure(state="disabled")
        self._set_status("批量测试中…")
        # 批量测试是确定总量的任务，用确定性进度条
        self.progress.configure(mode="determinate", maximum=len(self.bank) * len(models),
                                value=0)
        if not self.progress.winfo_ismapped():
            self.progress.pack(side="left", padx=(10, 0))
        self.progress.start(12)

        parallel = self.parallel_var.get()
        questions = list(self.bank)

        def work():
            def prog(done, total, r):
                self._post(lambda d=done, t=total, rr=r: self._batch_progress(d, t, rr))
            try:
                results = run_batch(
                    questions, models, parallel=parallel,
                    max_attempts=max_attempts, thinking=thinking,
                    max_tokens=max_tokens, progress=prog,
                    on_call=lambda rec: self.call_log.write(
                        {"run_id": self.call_run_tag, **rec}))
                html_path, pdf_path = make_report(results, meta={
                    "题目数": len(questions), "模型数": len(models),
                    "每题尝试次数": max_attempts, "模式": "并行" if parallel else "顺序",
                })
                summary = summarize(results)
            except Exception as e:
                self._post(lambda e=e: self._batch_failed(e))
                return
            self._post(lambda: self._batch_done(results, summary, html_path, pdf_path))

        threading.Thread(target=work, daemon=True).start()

    def _batch_progress(self, done, total, r):
        self.progress.stop()
        self.progress.configure(value=done)
        mark = "✅" if r["ok"] else ("⚠" if r["error"] else "❌")
        self._append(self.batch_text,
                     f"[{done}/{total}] {r['model']} · 第{r['q_index']}题 "
                     f"{' '.join(map(str, r['numbers']))} → {r['target']}  {mark}")
        self._set_status(f"批量测试中… {done}/{total}")

    def _batch_failed(self, e):
        self.batch_running = False
        self.batch_btn.configure(state="normal")
        self._hide_progress(f"批量测试失败：{e}")
        messagebox.showerror("错误", f"批量测试失败：{e}")

    def _batch_done(self, results, summary, html_path, pdf_path):
        self.batch_running = False
        self.batch_btn.configure(state="normal")
        self._hide_progress()
        leaders = [s for s in summary if s["rank"] == 1]
        if leaders:
            top = leaders[0]
            names = "、".join(s["model"] for s in leaders)
            label = "并列第一" if len(leaders) > 1 else "第一名"
            self._append(self.batch_text,
                         f"{label} {names}，共同题 {top['solved']}/{top['total']}"
                         f"（{top['rate']:.0%}）")
        else:
            self._append(self.batch_text, "没有共同作答的题目，本次不排名")
        self._set_status(f"测试完成，报告已生成：{html_path.name} / {pdf_path.name}")
        messagebox.showinfo(
            "批量测试完成",
            f"报告已生成：\nHTML {html_path}\nPDF   {pdf_path}")

    def _build_solutions(self):
        bar = self._card(self.root)
        head = tk.Frame(bar, bg=COLOR_CARD)
        head.pack(fill="x")
        ttk.Label(head, text="全部解法", font=FONT_BOLD,
                  background=COLOR_CARD).pack(side="left")
        self.sol_btn = ttk.Button(head, text="显示所有解法", command=self.on_solve)
        self.sol_btn.pack(side="right")
        ttk.Label(head, text="解法上限（留空/0=不限）", font=FONT
                  ).pack(side="right", padx=(0, 2))
        self.sol_limit_var = tk.StringVar(value="200")
        ttk.Entry(head, width=6, textvariable=self.sol_limit_var,
                  font=FONT).pack(side="right")

        self.sol_text = tk.Text(bar, height=6, font=("Consolas", 10), wrap="none",
                                state="disabled", bg="#fafbfe", relief="flat")
        self.sol_text.pack(fill="both", expand=True, pady=(6, 0))

    def _build_ai(self):
        bar = self._card(self.root)
        head = tk.Frame(bar, bg=COLOR_CARD)
        head.pack(fill="x")
        ttk.Label(head, text="AI 挑战", font=FONT_BOLD,
                  background=COLOR_CARD).pack(side="left")
        self.thinking_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(head, text="深度思考（更慢更强）",
                        variable=self.thinking_var).pack(side="right", padx=(0, 10))
        ttk.Label(head, text="输出上限", font=FONT).pack(side="right", padx=(0, 2))
        self.max_tokens_var = tk.StringVar(value="")
        self.max_tokens_entry = ttk.Entry(head, width=6, textvariable=self.max_tokens_var,
                                          font=FONT)
        self.max_tokens_entry.pack(side="right")
        ttk.Label(head, text="Token（留空用配置，0 不限）", font=FONT
                  ).pack(side="right", padx=(0, 2))
        self.ai_btn = ttk.Button(head, text="🤖 让 AI 来玩", command=self.on_ai_play,
                                 style="Primary.TButton")
        self.ai_btn.pack(side="right")

        self.ai_text = tk.Text(bar, height=7, font=("Consolas", 10), wrap="word",
                               state="disabled", bg="#fafbfe", relief="flat")
        self.ai_text.pack(fill="both", expand=True, pady=(6, 0))

    def _build_thinking(self):
        bar = self._card(self.root)
        ttk.Label(bar, text="AI 思考过程", font=FONT_BOLD,
                  background=COLOR_CARD).pack(anchor="w")
        self.think_text = tk.Text(bar, height=6, font=("Consolas", 9), wrap="word",
                                  state="disabled", bg="#fafbfe", relief="flat")
        self.think_text.pack(fill="both", expand=True, pady=(6, 0))
        self.token_label = ttk.Label(bar, text="Token：—", font=FONT,
                                     background=COLOR_CARD, foreground="#888")
        self.token_label.pack(anchor="e", pady=(4, 0))

    def _build_status(self):
        row = tk.Frame(self.root, bg=COLOR_BG)
        row.pack(anchor="w", padx=16, pady=(0, 8))
        self.status_row = row
        self.status = ttk.Label(row, text="就绪", font=FONT,
                                background=COLOR_BG, foreground="#666")
        self.status.pack(side="left")
        self.progress = ttk.Progressbar(row, mode="indeterminate", length=150)

    def _show_progress(self, text):
        """显示不定式进度条并更新状态文字（总量未知，只展示活跃状态）。"""
        self._set_status(text)
        if not self.progress.winfo_ismapped():
            self.progress.pack(side="left", padx=(10, 0))
        self.progress.configure(mode="indeterminate")
        self.progress.start(12)

    def _hide_progress(self, text="就绪"):
        self.progress.stop()
        self.progress.pack_forget()
        self._set_status(text)

    # ------------------------------------------------ 工具
    def _post(self, fn):
        """供工作线程调用：把 UI 更新排入队列，由主线程执行。"""
        self._queue.put(fn)

    def _drain_queue(self):
        while True:
            try:
                fn = self._queue.get_nowait()
            except queue.Empty:
                break
            fn()
        self.root.after(50, self._drain_queue)

    def _append(self, widget, msg):
        widget.configure(state="normal")
        widget.insert("end", msg + "\n")
        widget.see("end")
        widget.configure(state="disabled")

    def _set_status(self, text):
        self.status.configure(text=text)

    def _get_target(self):
        try:
            return Fraction(self.target_var.get().strip())
        except Exception:
            messagebox.showerror("错误", "目标数字无效")
            return None

    # ------------------------------------------------ 事件：出题
    def set_numbers(self, numbers):
        self.numbers = [int(x) for x in numbers]
        target = self.target_var.get().strip() or "24"
        for w in self.num_frame.winfo_children():
            w.destroy()
        for n in self.numbers:
            tk.Label(self.num_frame, text=str(n), width=3, font=FONT_NUM,
                     bg="#eef3ff", fg=COLOR_PRIMARY, padx=8, pady=2
                     ).pack(side="left", padx=6, pady=2)
        self.target_label.configure(text=f"目标：{target}")
        self.sol_text.configure(state="normal")
        self.sol_text.delete("1.0", "end")
        self.sol_text.configure(state="disabled")
        self._set_status(f"已出题：{self.numbers} → {target}")

    def on_random(self):
        if getattr(self, "generating", False):
            return
        target = self._get_target()
        if target is None:
            return
        try:
            n = int(self.count_var.get())
            lo, hi = map(int, self.rng_var.get().split("-"))
        except Exception:
            messagebox.showerror("错误", "个数或范围格式无效（范围如 1-12）")
            return
        self.generating = True
        self.gen_btn.configure(state="disabled")
        self._show_progress("出题中…")

        # 拒绝采样：反复随机直到有解，后台线程执行并汇报尝试次数。
        # n 较大时单次"无解"判定要穷举到底（可达数十秒），故限制重摇次数
        def work():
            numbers = random_numbers(n, lo, hi)
            tries = 200 if n <= 5 else 5
            for attempt in range(1, tries + 1):
                self._post(lambda a=attempt: self._show_progress(
                    f"出题中… 第 {a} 组尝试"))
                if has_solution(numbers, target):
                    break
                numbers = random_numbers(n, lo, hi)
            else:
                numbers = None
            self._post(lambda: self._random_done(numbers))

        threading.Thread(target=work, daemon=True).start()

    def _random_done(self, numbers):
        self.generating = False
        self.gen_btn.configure(state="normal")
        self._hide_progress()
        if numbers is None:
            messagebox.showwarning("出题", "未找到有解组合，请调整范围或目标")
            return
        self.set_numbers(numbers)

    # ------------------------------------------------ 事件：求解
    def on_solve(self):
        target = self._get_target()
        if target is None or self.solving:
            return
        raw = self.sol_limit_var.get().strip()
        if raw and not raw.isdigit():
            messagebox.showerror("错误", "解法上限须为非负整数（留空或 0 表示不限制）")
            return
        max_sol = int(raw) if raw else 0
        if max_sol == 0 and len(self.numbers) > 5 and not messagebox.askyesno(
                "提示", f"{len(self.numbers)} 个数字的全量穷举求解可能需要较长时间（实测 6 个数约 1 分钟），继续？"):
            return
        self.solving = True
        self.sol_btn.configure(state="disabled")
        self._show_progress("求解中…")

        def work():
            def prog(explored):
                self._post(lambda c=explored: self._show_progress(
                    f"求解中… 已探索 {c:,} 个节点"))
            solutions = solve_all(self.numbers, target, progress=prog,
                                  max_solutions=max_sol, distinct_text=True)
            self._post(lambda: self._show_solutions(solutions, target, max_sol))

        threading.Thread(target=work, daemon=True).start()

    def _show_solutions(self, solutions, target, max_sol=0):
        self.solving = False
        self.sol_btn.configure(state="normal")
        self._hide_progress()
        self.sol_text.configure(state="normal")
        self.sol_text.delete("1.0", "end")
        if not solutions:
            self.sol_text.insert("end", "❌ 无解：无法通过加减乘除得到目标。")
            self._set_status("求解完成：本题无解")
        else:
            limit = 200
            for i, node in enumerate(solutions[:limit], 1):
                self.sol_text.insert("end", f"{i:4d}. {node.fmt()} = {target}\n")
            if max_sol and len(solutions) >= max_sol:
                self.sol_text.insert(
                    "end", f"…（已达到解法上限 {max_sol}，提前停止搜索，可能还有更多解）")
                self._set_status(f"求解完成：找到 {len(solutions)} 个解（达上限提前停止）")
            elif len(solutions) > limit:
                self.sol_text.insert("end", f"…（共 {len(solutions)} 个，仅显示前 {limit} 个）")
                self._set_status(f"求解完成：共 {len(solutions)} 条不同的显示算式")
            else:
                self._set_status(f"求解完成：共 {len(solutions)} 条不同的显示算式")
        self.sol_text.configure(state="disabled")

    # ------------------------------------------------ 事件：AI
    def on_ai_play(self):
        target = self._get_target()
        if target is None or self.ai_running:
            return
        self.ai_running = True
        self.ai_btn.configure(state="disabled")
        self._set_status("AI 思考中…")
        self._clear_thinking()
        ui_say = lambda msg: self._post(lambda: self._append(self.ai_text, msg))
        # 不勾选时显式关闭思考，而不是不传该字段（避免落到模型默认开启）
        thinking = "enabled" if self.thinking_var.get() else "disabled"
        raw = self.max_tokens_var.get().strip()
        if raw and not raw.isdigit():
            messagebox.showerror("错误", "输出上限须为非负整数（留空用配置，0 表示不限）")
            self.ai_running = False
            return
        max_tokens = int(raw) if raw else None
        # 每次运行前重读 .env 的模型列表，实时生效；当前选中项被删掉时回退到第一项
        models = load_model_list()
        self.model_box.configure(values=models)
        if self.model_var.get().strip() not in models:
            self.model_box.set(models[0])
        model = self.model_var.get().strip() or None

        def work():
            try:
                ok, expr, attempts = play_round(
                    self.numbers, target, say=ui_say, thinking=thinking,
                    max_tokens=max_tokens, model=model,
                    on_call=lambda rec: self.call_log.write(
                        {"run_id": self.call_run_tag, **rec}),
                    on_meta=lambda a, resp: self._post(
                        lambda: self._show_ai_meta(a, resp)))
                summary = (f"AI 用了 {attempts} 次尝试答对：{expr} = {target}"
                           if ok else f"AI 尝试 {attempts} 次后未能答出")
            except Exception as e:
                ok, summary = False, f"AI 调用失败：{e}"
            self._post(lambda: self._ai_done(ok, summary))

        threading.Thread(target=work, daemon=True).start()

    def _clear_thinking(self):
        """清空上一局 AI 数据：挑战记录、思考过程与 token 显示。"""
        for widget in (self.ai_text, self.think_text):
            widget.configure(state="normal")
            widget.delete("1.0", "end")
            widget.configure(state="disabled")
        self.token_label.configure(text="Token：—")

    def _show_ai_meta(self, attempt, resp):
        """展示单次请求的思考过程与 token 用量（在主线程执行）。"""
        self._append(self.think_text, f"—— 第 {attempt} 次请求 ——")
        self._append(self.think_text,
                     resp["reasoning"].strip() if resp["reasoning"]
                     else "（本次无思考过程输出）")
        if resp.get("finish_reason") == "length":
            self._append(self.think_text,
                         "⚠ 本次输出被“输出上限”截断，思考或答案可能不完整")
        usage = resp["usage"]
        if usage:
            pt = usage.get("prompt_tokens", "?")
            ct = usage.get("completion_tokens", "?")
            tt = usage.get("total_tokens", "?")
            details = usage.get("completion_tokens_details") or {}
            rt = details.get("reasoning_tokens")
            extra = f"（思考 {rt}）" if rt else ""
            self.token_label.configure(
                text=f"最近一次请求 Token — 输入 {pt} · 输出 {ct}{extra} · 合计 {tt}")

    def _ai_done(self, ok, summary):
        self.ai_running = False
        self.ai_btn.configure(state="normal")
        self._append(self.ai_text, "=" * 40)
        self._append(self.ai_text, summary)
        self._set_status(summary)


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    root = tk.Tk()
    style = ttk.Style(root)
    if "vista" in style.theme_names():
        style.theme_use("vista")
    style.configure("Primary.TButton", font=FONT_BOLD)

    App(root)
    root.mainloop()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
