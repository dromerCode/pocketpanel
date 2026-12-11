"""Inicio de sesión guiado: el CLI del motor corre en una PTY del host; el panel saca el enlace de lo que pinta y le
teclea el código que pega el usuario. Así no hace falta abrir la Terminal. Con código de dispositivo (Codex) es al
revés: el CLI da un código que el usuario escribe en la página, y el panel solo espera a que haya sesión."""
import asyncio
import re

# Secuencias de escape (CSI, OSC, de dos caracteres) y retornos de carro
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]|\r")
TAIL = 600


def clean(s: str) -> str:
    return ANSI.sub("", s)


class LoginSession:
    """Una sesión de login en marcha. `proc` es el proceso con PTY (stdout.read / stdin.write / close) y `check` una
    corrutina que dice si ya hay sesión iniciada."""

    def __init__(self, engine, proc, check, poll: float = 1.0):
        self.engine, self.proc, self.check, self.poll = engine, proc, check, poll
        self.text = ""
        self.url: str | None = None
        self.code: str | None = None  # código de dispositivo, si el motor lo usa
        self.ended = asyncio.Event()
        self._url_seen = asyncio.Event()
        self._answered: set = set()
        self._at = 0  # dónde acaba el enlace (el código va detrás)
        self._reader = asyncio.create_task(self._read())

    async def _read(self):
        try:
            while True:
                chunk = await self.proc.stdout.read(4096)
                if not chunk:
                    break
                if isinstance(chunk, bytes):
                    chunk = chunk.decode(errors="replace")
                self.text = (self.text + clean(chunk))[-20000:]
                for needle, keys in self.engine.login_keys:  # menús previos: se contestan una vez
                    if needle not in self._answered and needle in self.text:
                        self._answered.add(needle)
                        self.proc.stdin.write(keys)
                # Solo cuando el enlace ya ha terminado (le sigue algo): puede llegar partido en varios trozos
                m = self.engine.login_url.search(self.text)
                if self.url is None and m and m.end() < len(self.text):
                    self.url = m.group(0)
                    self._at = m.end()
                device = getattr(self.engine, "login_device", None)
                if self.url and device and self.code is None:
                    c = device.search(self.text, self._at)
                    if c and c.end() < len(self.text):  # entero, como el enlace
                        self.code = c.group(0)
                if self.url and (not device or self.code):
                    self._url_seen.set()
        except Exception:  # noqa: BLE001 — la conexión se ha caído: la sesión termina
            pass
        finally:
            self.ended.set()

    def tail(self) -> str:
        lines = [l.strip() for l in self.text.splitlines() if l.strip()]
        return "\n".join(lines)[-TAIL:]

    async def wait_url(self, timeout: float) -> str | None:
        """El enlace (y el código de dispositivo, si hace falta) o None si no llega a tiempo."""
        waits = [asyncio.create_task(self._url_seen.wait()), asyncio.create_task(self.ended.wait())]
        await asyncio.wait(waits, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        for t in waits:
            t.cancel()
        return self.url if self._url_seen.is_set() else None

    async def send_code(self, code: str, timeout: float = 60) -> tuple[bool, str]:
        """Teclea el código y espera a que haya sesión. (True, "") o (False, por qué)."""
        code = code.strip()
        mark = len(self.text)
        self.proc.stdin.write(code)
        await asyncio.sleep(0.2)  # aparte del Intro: algunos CLI toman el pegado y el Intro por separado
        self.proc.stdin.write("\r")
        r = await self._until_login(timeout, mark, code)
        return r or (False, "No ha terminado a tiempo. Prueba otra vez o hazlo desde la Terminal.")

    async def wait_login(self, timeout: float = 50) -> tuple[bool, str]:
        """Login por código de dispositivo: espera a que el usuario termine en la página. (False, "") = aún no."""
        return await self._until_login(timeout, len(self.text)) or (False, "")

    async def _until_login(self, timeout: float, mark: int, typed: str = ""):
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while loop.time() < end:
            if await self.check():
                self.close()
                return True, ""
            if self.ended.is_set():
                said = self.text[mark:]
                said = (said.replace(typed, "", 1) if typed else said).strip()  # sin el eco de lo tecleado
                return False, said[-TAIL:] or "El programa se ha cerrado sin iniciar sesión."
            await asyncio.sleep(self.poll)
        return None

    def close(self) -> None:
        try:
            self.proc.close()
        except Exception:  # noqa: BLE001
            pass
        self._reader.cancel()
