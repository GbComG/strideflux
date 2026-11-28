"""Translate the pinned Garmin console prompts to native, private dialogs."""
from codecs import getincrementaldecoder
from pathlib import Path
from queue import Empty, Queue, SimpleQueue
import re
from subprocess import TimeoutExpired
from threading import Event, Thread
from time import monotonic

from app.core.logging import get_logger
from app.core.win_pseudoconsole import Pseudoconsole


logger = get_logger("runnerdata.garmin_sidecar")
_VT = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")
_PROMPTS = (("email", "Email:"), ("password", "Password:"), ("mfa", "Enter MFA code:"))
_OUTCOMES = {
    "MFA code may be incorrect or expired.": ("garmin_auth_invalid_mfa", "验证码不正确或已过期。"),
    "Invalid email or password.": ("garmin_auth_invalid_credentials", "邮箱或密码未通过验证。"),
    "Too many requests. Please wait a few minutes and try again.": ("garmin_auth_rate_limited", "请求过于频繁。请稍后重试。"),
    "Authentication request failed": ("garmin_auth_network", "暂时无法连接 Garmin。请检查网络后重试。"),
    "Network error": ("garmin_auth_network", "暂时无法连接 Garmin。请检查网络后重试。"),
    "profile/settings from the saved tokens failed.": ("garmin_auth_verification_failed", "授权后未能验证 Garmin 账户。"),
}


class GarminAuthorization:
    def __init__(self, exe: Path, env, cwd: Path, notify, guard):
        self.cancelled = Event()
        self.completed = Event()
        self.returncode = None
        self.events = SimpleQueue()
        self.notify = notify
        self.phase = 0
        self.outcome = None
        self.tail = ""
        self.decoder = getincrementaldecoder("utf-8")("replace")
        self.child = Pseudoconsole(exe, ["--force-reauth"], env, cwd, self._output)
        if guard.assign(self.child) != "job":
            self.child.close()
            raise OSError("Garmin authorization guard unavailable")
        self.worker = Thread(target=self._run, name="Garmin authorization", daemon=True)
        self.worker.start()

    def _output(self, raw):
        if self.cancelled.is_set():
            return
        self.tail = (self.tail + self.decoder.decode(raw))[-2048:]
        text = _VT.sub("", self.tail).rstrip()
        if self.phase >= 2:
            for line in text.splitlines():
                clean = line.strip().removeprefix("✗ ").strip()
                if clean in _OUTCOMES:
                    self.outcome = _OUTCOMES[clean]
        if self.phase < len(_PROMPTS):
            field, label = _PROMPTS[self.phase]
            if text.endswith(label):
                self.tail = ""
                self.phase += 1
                self.events.put(field)

    def _run(self):
        code = 1
        deadline = monotonic() + 300
        try:
            while not self.cancelled.is_set():
                code = self.child.poll()
                if code is not None:
                    break
                if monotonic() >= deadline:
                    code = 1
                    logger.warning("garmin_authorization_timed_out")
                    break
                try:
                    field = self.events.get(timeout=.1)
                except Empty:
                    continue
                response = Queue(maxsize=1)
                self.notify(("garmin_prompt", (field, response, self.cancelled)))
                while not self.cancelled.is_set() and self.child.poll() is None and monotonic() < deadline:
                    try:
                        value = response.get(timeout=.1)
                    except Empty:
                        continue
                    if not value:
                        self.cancelled.set()
                        break
                    try:
                        self.child.send(value)
                    finally:
                        del value
                    break
        except (OSError, ValueError):
            code = 1
            logger.exception("garmin_authorization_transport_failed")
        finally:
            was_cancelled = self.cancelled.is_set()
            if was_cancelled:
                self.cancelled.set()
            try:
                self.child.close()
            except (OSError, TimeoutExpired):
                code = 1
                logger.exception("garmin_authorization_cleanup_failed")
            finally:
                self.cancelled.set()
                self.tail = ""
                self.returncode = 1 if code is None else code
                self.completed.set()
                if not was_cancelled:
                    success = self.returncode == 0
                    reason, message = self.outcome or ("garmin_auth_failed", "Garmin 授权未完成。")
                    logger.info("garmin_authorization_finished", extra={"status": self.returncode})
                    if not success:
                        logger.warning(reason)
                    self.notify(("garmin_result", (success, message)))

    def poll(self):
        return self.returncode

    def terminate(self):
        self.cancelled.set()
        self.child.terminate()

    kill = terminate

    def wait(self, timeout):
        if not self.completed.wait(timeout):
            raise TimeoutExpired("Garmin authorization", timeout)
        return self.returncode

