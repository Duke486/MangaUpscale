"""Desktop session lifecycle via QProcess JSON-line streaming IPC."""

import json
import os
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QProcess, QProcessEnvironment, QTimer
from PySide6.QtWidgets import QApplication

from backend.fileio import atomic_json, read_text_shared
from backend.runtime_config import load_runtime

ROOT = Path(__file__).resolve().parent
messagebox = None
CREATE_NO_WINDOW = 0x08000000

STATES = {
    "restarting-bw": "重新处理黑白页，彩页缓存保留",
    "skipped-user": "已标记跳过",
    "skipped-existing": "成品已存在，直接跳过",
    "skipped-conflict": "同名冲突跳过",
    "page-inference": "正在超分推理",
    "keep-original": "分辨率足够，保留原尺寸",
    "preparing-engine": "准备彩页加速引擎",
    "building-engine": "首次编译彩页加速引擎",
    "engine-built": "彩页加速引擎就绪",
    "engine-cache-hit": "复用彩页加速引擎",
    "copying": "正在预取网盘缓存",
    "retrying_source": "网络读取波动，正在重试",
    "analysing-pages": "分析页面尺寸与色彩",
    "packaging-jpeg": "写入 CBZ 成品",
    "verifying": "校验成品完整性",
    "complete": "处理完成",
    "reported": "扫描完成",
    "finished": "全部任务完成",
    "finished_with_errors": "处理结束（部分分卷异常）",
    "blocked": "磁盘空间不足，已暂停",
    "failed": "处理失败",
    "stopped": "已停止，进度已保存",
    "paused": "已暂停",
    "running": "正在处理",
}

FRIENDLY_ERRORS = {
    "insufficient_disk_space": "本地磁盘空间不足",
    "input_unavailable": "漫画源目录或压缩包无法访问",
    "output_overlaps_input": "成品保存目录不能设在漫画源目录内部，请在右上角「全局设置」中另选目录",
    "no_supported_pages_or_archives": "所选位置未找到支持的漫画压缩包（ZIP/CBZ/EPUB）或图片",
    "another_janai_task_is_running": "GPU 正在运行另一个漫画超分任务",
}


def read_json(path):
    try:
        value = json.loads(read_text_shared(path))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


class Controller:
    def is_running(self):
        return bool(
            getattr(self, "runner_proc", None) is not None
            and self.runner_proc.state() != QProcess.NotRunning
        )

    def send_runner_cmd(self, **payload):
        if self.is_running():
            line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
            self.runner_proc.write(line)
            return True
        return False

    def start(self, run, output_conflicts=None, *, trial=False, book_ids=None):
        if self.is_running():
            return
        if hasattr(self, "selected_inputs"):
            inputs = self.selected_inputs()
        else:
            raw_source = self.source.get().strip()
            inputs = [raw_source] if raw_source else []
        output = self.output.get().strip()
        cache = self.cache.get().strip()
        if not inputs:
            messagebox.showerror("请选择漫画", "请先选择或拖入漫画文件夹 / 压缩包。")
            return
        if not output or not cache:
            messagebox.showerror(
                "缺少目录配置", "请在右上角「全局设置」中检查成品输出目录与缓存目录。"
            )
            return
        try:
            samples = int(self.samples.get())
            page_height = int(self.threshold_scale.value())
            if not 1 <= samples <= 10 or not 400 <= page_height <= 2732:
                raise ValueError()
        except ValueError:
            messagebox.showerror("参数错误", "触发长边范围 400–2732 px，抽检页数 1–10。")
            return

        runtime = load_runtime(ROOT / "runtime.json")
        if not runtime or not Path(runtime.get("python", "")).is_file():
            messagebox.showerror("运行环境不可用", "runtime.json 中配置的 Python 路径不存在。")
            return

        self.save_paths(add_recent=inputs[0])

        bw_code = {"平涂": "flat", "强制全局彩页": "color"}.get(self.bw_mode.get(), "manga")
        conflicts = output_conflicts or self.conflict_policy

        cfg_dir = Path(tempfile.gettempdir()) / "MangaUpscale-ipc"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        self._session_cfg_path = cfg_dir / f"session-{os.getpid()}-{int(time.time() * 1000)}.json"

        cfg = {
            "inputs": inputs,
            "output": output,
            "cache": cache,
            "runtime": str(ROOT / "runtime.json"),
            "bw_mode": bw_code,
            "page_height": page_height,
            "samples": samples,
            "skip_large": bool(self.skip_large.get()),
            "conflicts": conflicts,
            "auto_clean_cache": bool(getattr(self, "auto_clean_cache", True)),
            "report_only": not bool(run),
            "book_ids": list(book_ids) if book_ids else None,
        }
        atomic_json(self._session_cfg_path, cfg)

        proc = QProcess(self)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("MANGA_OWNER_PID", str(os.getpid()))
        env.insert("PYTHONIOENCODING", "utf-8")
        proc.setProcessEnvironment(env)
        proc.readyReadStandardOutput.connect(self._on_runner_stdout)
        proc.readyReadStandardError.connect(self._on_runner_stderr)
        proc.finished.connect(self._on_runner_finished)
        proc.errorOccurred.connect(self._on_runner_error)

        self.runner_proc = proc
        self._stdout_buffer = b""
        self._stderr_buffer = b""
        self._stderr_lines = []
        self.started_at = time.time()
        self.open_trial_when_ready = trial
        self.page_timings = {}
        self.active_book_id = None
        self.active_book_index = 0
        self.active_book_total = 0

        proc.start(
            runtime["python"],
            [
                "-B",
                "-u",
                str(ROOT / "backend/session_runner.py"),
                "--config",
                str(self._session_cfg_path),
            ],
        )
        if not proc.waitForStarted(5000):
            self.runner_proc = None
            messagebox.showerror("启动失败", "无法启动后台处理引擎。")
            return

        self.busy(True)
        self.status.set("正在扫描漫画库…")
        self.detail.set("智能匹配全局缓存池")
        src_hint = f" · {len(inputs)} 个源路径" if len(inputs) > 1 else ""
        retry_hint = f"（仅处理 {len(book_ids)} 本指定分卷）" if book_ids else ""
        self.log(
            f"已启动{'超分队列' if run else '快速扫描'}{src_hint}{retry_hint} · 触发阈值 < {page_height} px"
        )

    def _on_runner_stdout(self):
        if not self.runner_proc:
            return
        self._stdout_buffer += bytes(self.runner_proc.readAllStandardOutput())
        while b"\n" in self._stdout_buffer:
            raw_line, self._stdout_buffer = self._stdout_buffer.split(b"\n", 1)
            line = raw_line.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            self._handle_runner_event(msg)

    def _handle_runner_event(self, msg: dict):
        ev = msg.get("event")
        ts = msg.get("ts")

        if ev == "scan_started":
            total = msg.get("total", 0)
            self.status.set(f"正在扫描目录（共发现 {total} 项）…")
            self.progress.configure(mode="determinate", maximum=max(1, total), value=0)

        elif ev == "scan_progress":
            checked = msg.get("checked", 0)
            total = msg.get("total", 1)
            selected = msg.get("selected", 0)
            pct = msg.get("needs_upscale_percent")
            pct_str = f"{pct}%" if pct is not None else "—"
            self.progress.configure(mode="determinate", maximum=max(1, total), value=checked)
            self.summary.set(
                f"扫描中 {checked}/{total} · 需超分 {selected} 本（{pct_str}）· 无需 {msg.get('not_needed', 0)} 本"
            )

        elif ev == "scan_complete":
            s = msg.get("summary", {})
            books = msg.get("books", [])
            pct = s.get("needs_upscale_percent")
            pct_str = f"{pct}%" if pct is not None else "—"
            self.summary.set(
                f"共 {s.get('checked', 0)} 本 · 需超分 {s.get('selected', 0)} 本（{pct_str}）· "
                f"无需 {s.get('not_needed', 0)} 本"
                + (f" · 异常 {s['failed']} 本" if s.get("failed") else "")
            )
            self.set_queue_books(books)
            if s.get("name_conflicts_skipped"):
                self.log(f"已跳过 {s['name_conflicts_skipped']} 个重名冲突项", ts)

        elif ev == "batch_progress":
            done = msg.get("task_completed", 0)
            total = msg.get("task_total", 0)
            skipped = msg.get("task_skipped", 0)
            failed = msg.get("task_failed", 0)
            parts = [f"队列进度 {done} / {total} 本"]
            if skipped:
                parts.append(f"跳过 {skipped}")
            if failed:
                parts.append(f"失败 {failed}")
            self.detail.set(" · ".join(parts))

        elif ev == "book_started":
            bid = msg.get("book_id")
            self.active_book_id = bid
            self.active_book_index = msg.get("index", 1)
            self.active_book_total = msg.get("total", 1)
            self.active_book_progress = None
            title = msg.get("title", "")
            self.update_book_row(bid, state="running", mode=msg.get("mode"))
            self.status.set(f"[{self.active_book_index}/{self.active_book_total}] {title} · 准备中")
            self.log(f"开始处理：{title}", ts)
            if hasattr(self, "preview"):
                self.preview.on_active_book_changed(bid)

        elif ev == "book_state":
            bid = msg.get("book_id")
            st = msg.get("state", "")
            self.update_book_row(
                bid,
                state=st,
                mode=msg.get("mode"),
                output_path=msg.get("output_path"),
                error_code=msg.get("code"),
            )
            title = self.book_title(bid)
            if st == "complete":
                self.log(f"✓ 已完成：{title}", ts)
                self.refresh_storage_footer()
                if hasattr(self, "preview"):
                    self.preview.notify_page_ready(bid)
            elif st == "skipped-existing":
                self.log(f"↷ 成品已存在，跳过：{title}", ts)
            elif st == "skipped-user":
                self.log(f"⊘ 已跳过：{title}", ts)
            elif st == "restarting-bw":
                m_lbl = {"flat": "平涂", "color": "全页彩色"}.get(msg.get("mode"), "传统日漫")
                self.log(f"↻ 切换画风为「{m_lbl}」并重做：{title}", ts)
            elif st == "failed":
                code = msg.get("code") or msg.get("error_type") or "未知错误"
                if code == "unexpected_blank_page":
                    code = f"第 {msg.get('page')} 页疑似异常白页"
                self.log(f"✕ 处理失败：{title}（{code}）", ts)

        elif ev == "page_complete":
            bid = msg.get("book_id")
            done = msg.get("completed", 0)
            total = msg.get("total", 1)
            self.active_book_progress = (done, total)
            title = self.book_title(bid)
            self.progress.configure(mode="determinate", maximum=max(1, total), value=done)
            self.update_book_row(bid, state="running", progress=(done, total))

            inf_s = msg.get("inference_s", 0)
            dec_s = msg.get("decode_s", 0)
            if inf_s > 0:
                samples = self.page_timings.setdefault(bid, [])
                samples.append(inf_s + dec_s)
                del samples[:-12]

            eta_str = ""
            samples = self.page_timings.get(bid, [])
            if len(samples) >= 3 and total > done:
                rem = round((total - done) * sum(samples) / len(samples))
                if rem > 0:
                    eta_str = (
                        f" · 约剩 {rem // 60}分{rem % 60}秒" if rem >= 60 else f" · 约剩 {rem}秒"
                    )

            self.status.set(
                f"[{self.active_book_index}/{self.active_book_total}] {title} · {done}/{total} 页{eta_str}"
            )
            if (
                not msg.get("cached")
                and not msg.get("passthrough")
                and (done == 1 or done == total or done % 5 == 0)
            ):
                model_lbl = msg.get("model", "")
                self.log(f"{title} · {done}/{total} 页 · {model_lbl} · 推理 {inf_s:.2f}s", ts)
            if hasattr(self, "preview"):
                self.preview.notify_page_ready(bid)

        elif ev in ("state", "engine"):
            st = msg.get("state", "")
            text = STATES.get(st, st)
            bid = msg.get("book_id") or self.active_book_id
            prefix = ""
            if bid and self.active_book_total:
                prefix = (
                    f"[{self.active_book_index}/{self.active_book_total}] {self.book_title(bid)} · "
                )
            if msg.get("total_bytes"):
                mb_done = msg.get("bytes", 0) / 1048576
                mb_tot = msg["total_bytes"] / 1048576
                text += f" {mb_done:.1f}/{mb_tot:.1f} MB"
                self.progress.configure(
                    mode="determinate", maximum=msg["total_bytes"], value=msg.get("bytes", 0)
                )
            elif msg.get("total"):
                text += f" {msg.get('completed', 0)}/{msg['total']}"
                self.progress.configure(
                    mode="determinate", maximum=msg["total"], value=msg.get("completed", 0)
                )
            self.status.set(prefix + text)
            if st in ("building-engine", "engine-built"):
                self.log(text, ts)

        elif ev == "pause_changed":
            self.paused = bool(msg.get("paused"))
            self.pause_button.setText("继续" if self.paused else "暂停")
            self.status.set("已暂停" if self.paused else "继续处理…")
            self._update_status_pill(self.status.get())

        elif ev == "default_mode_applied":
            m_lbl = {"flat": "平涂", "color": "强制全局彩页"}.get(msg.get("mode"), "传统日漫")
            self.bw_mode.set(m_lbl)
            for b in getattr(self, "mode_buttons", []):
                b.setChecked(b.property("mode_name") == m_lbl)
            self.log(f"默认画风已更新为「{m_lbl}」（重新排队 {msg.get('requeued', 0)} 本）", ts)

        elif ev == "session_error":
            code = msg.get("code", "processing_failed")
            friendly = FRIENDLY_ERRORS.get(code, f"任务异常中止：{code}")
            self.status.set(friendly)
            self.log(f"✕ 错误：{friendly} ({msg.get('error_type', '')})", ts)

        elif ev == "session_finished":
            st = msg.get("state", "finished")
            if st == "reported":
                self.status.set("扫描完成")
            elif st == "stopped":
                self.status.set("已停止，下次可直接继续")
            elif st == "blocked":
                self.status.set("本地磁盘空间不足，已停止")
            elif st == "finished_with_errors":
                self.status.set("处理结束，部分漫画失败（详见队列）")
            else:
                self.status.set("全部处理完成")

            if st in ("finished", "finished_with_errors"):
                started = getattr(self, "started_at", 0)
                elapsed = max(0, round(time.time() - started)) if started else 0
                if elapsed >= 3600:
                    hrs, rem = divmod(elapsed, 3600)
                    mins, secs = divmod(rem, 60)
                    dur_str = f"{hrs}小时{mins}分{secs}秒"
                elif elapsed >= 60:
                    mins, secs = divmod(elapsed, 60)
                    dur_str = f"{mins}分{secs}秒"
                else:
                    dur_str = f"{elapsed}秒"
                summary = msg.get("summary") or {}
                completed = int(msg.get("completed", 0))
                skipped = int(msg.get("skipped", 0))
                failed = int(msg.get("failed", summary.get("failed", 0)))
                self.log(
                    f"处理汇总：完成 {completed} 本，跳过 {skipped} 本，失败 {failed} 本 · 总耗时 {dur_str}",
                    ts,
                )
                if hasattr(self, "isActiveWindow") and not self.isActiveWindow():
                    QApplication.alert(self, 0)

    def _on_runner_stderr(self, flush=False):
        if not getattr(self, "runner_proc", None):
            return
        chunk = bytes(self.runner_proc.readAllStandardError())
        if chunk:
            self._stderr_buffer = getattr(self, "_stderr_buffer", b"") + chunk
        buf = getattr(self, "_stderr_buffer", b"")
        lines_store = getattr(self, "_stderr_lines", None)
        if lines_store is None:
            self._stderr_lines = []
            lines_store = self._stderr_lines
        while b"\n" in buf:
            raw_line, buf = buf.split(b"\n", 1)
            text = raw_line.decode("utf-8", "replace").strip()
            if text:
                lines_store.append(text)
        if flush and buf:
            text = buf.decode("utf-8", "replace").strip()
            if text:
                lines_store.append(text)
            buf = b""
        self._stderr_buffer = buf
        if len(lines_store) > 40:
            del lines_store[:-40]

    def _on_runner_error(self, error):
        if getattr(self, "stopping", False):
            return
        if error == QProcess.ProcessError.FailedToStart:
            self.log("✕ 后台引擎启动失败（FailedToStart），请检查 runtime.json 与 Python 环境。")
            self.status.set("后台引擎启动失败")
        elif error == QProcess.ProcessError.Crashed:
            self._on_runner_stderr(flush=True)
            tail = getattr(self, "_stderr_lines", [])
            hint = f"：{tail[-1]}" if tail else ""
            self.log(f"✕ 后台引擎异常崩溃（Crashed）{hint}")
            self.status.set("后台引擎异常崩溃，详见运行动态")

    def _on_runner_finished(self, code, _status):
        self._on_runner_stdout()
        self._on_runner_stderr(flush=True)
        if getattr(self, "_session_cfg_path", None):
            self._session_cfg_path.unlink(missing_ok=True)
            self._session_cfg_path = None

        stderr_lines = list(getattr(self, "_stderr_lines", []))
        self.runner_proc = None
        was_stopping = getattr(self, "stopping", False)
        self.stopping = False
        self.busy(False)
        self.refresh_storage_footer()

        if not was_stopping and code not in (0, 2) and stderr_lines:
            self.log(f"✕ 后台进程非正常退出（exit={code}），诊断日志：")
            for diag in stderr_lines[-12:]:
                self.log(f"   | {diag}")
            if "异常" not in self.status.get() and "失败" not in self.status.get():
                self.status.set(f"后台进程异常退出（代码 {code}），详见运行动态")

        if was_stopping:
            self.status.set("已停止，下次可直接继续")
            if getattr(self, "close_after_stop", False):
                self.closing = True
                self.preview.shutdown()
                self.close()
                return

        if getattr(self, "open_trial_when_ready", False) and code == 0:
            self.open_trial_when_ready = False
            if any(b.get("needs_upscale") for b in getattr(self, "queue_books", [])):
                QTimer.singleShot(50, self.open_trial)
            else:
                self.log("当前所选漫画分辨率均已达标，无需对比超分。")
