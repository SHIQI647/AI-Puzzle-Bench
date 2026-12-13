# -*- coding: utf-8 -*-
"""每次模型调用的追加日志（JSONL）。

设计目标：
  - 每写完一条立即 flush，进程被杀也不会丢失已完成调用
  - 线程安全：Web 快测/批量测试都是多线程并发
  - 日志失败不拖垮测试：磁盘/编码异常只计数，不抛出
"""

import json
import threading
import time
from pathlib import Path


class CallLogger:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._fh = self.path.open("a", encoding="utf-8")
        self.errors = 0

    def write(self, record):
        """追加一条调用记录；失败不抛异常。"""
        rec = dict(record)
        rec.setdefault("ts", time.time())
        try:
            line = json.dumps(rec, ensure_ascii=False, default=str)
            with self._lock:
                self._fh.write(line + "\n")
                self._fh.flush()
        except Exception:
            self.errors += 1

    def close(self):
        with self._lock:
            try:
                self._fh.close()
            except Exception:
                pass
