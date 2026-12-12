import asyncio
import re

from app.modules.asistente.login import LoginSession, clean


class Pty:
    """Un CLI de login falso en una PTY: lo que «pinta» se mete con show(); lo que se le escribe queda en written."""

    def __init__(self):
        self.q: asyncio.Queue = asyncio.Queue()
        self.written: list = []
        self.closed = False
        self.stdout, self.stdin = self, self

    def show(self, s):
        self.q.put_nowait(s)

    async def read(self, n):
        return await self.q.get()

    def write(self, s):
        self.written.append(s)

    def close(self):
        self.closed = True
        self.q.put_nowait("")


class Eng:
    login_url = re.compile(r"https://accounts\.example\.com/\S+")
    login_keys = (("Select login method", "\r"),)


def checker(results):
    async def check():
        return results.pop(0) if results else False
    return check


def test_clean_strips_terminal_codes():
    assert clean("\x1b[?25l\x1b[5CHola\x1b]11;?\x07\r\n\x1b[1;32mya\x1b[0m") == "Hola\nya"


async def test_finds_the_url_after_answering_the_menu():
    p = Pty()
    s = LoginSession(Eng(), p, checker([]))
    p.show("\x1b[2J Welcome. Select login method:\r\n > 1. Google OAuth")
    await asyncio.sleep(0.05)
    assert p.written == ["\r"]  # elige la primera opción una sola vez
    p.show("Select login method again?")
    p.show("Open the URL:\r\n https://accounts.example.com/o/auth?a=1&b=2\x1b[0m\r\n")
    assert await s.wait_url(1) == "https://accounts.example.com/o/auth?a=1&b=2"
    assert p.written == ["\r"]
    s.close()
    assert p.closed


async def test_no_url_gives_none_and_the_screen_text():
    p = Pty()
    s = LoginSession(Eng(), p, checker([]))
    p.show("error: no network\r\n")
    assert await s.wait_url(0.2) is None
    assert "no network" in s.tail()
    s.close()


async def test_code_is_typed_and_login_is_checked():
    p = Pty()
    s = LoginSession(Eng(), p, checker([False, True]), poll=0.01)
    p.show("https://accounts.example.com/x\r\nPaste code: ")
    await s.wait_url(1)
    assert await s.send_code(" abc-123 \n", timeout=1) == (True, "")
    assert "".join(p.written).endswith("abc-123\r")
    assert p.closed  # con la sesión iniciada se cierra el CLI


async def test_code_rejected_when_the_cli_exits_without_login():
    p = Pty()
    s = LoginSession(Eng(), p, checker([]), poll=0.01)
    p.show("https://accounts.example.com/x\r\n")
    await s.wait_url(1)
    task = asyncio.create_task(s.send_code("malo", timeout=2))
    await asyncio.sleep(0.03)
    p.show("malo\r\nInvalid code\r\n")  # la PTY repite lo tecleado
    p.show("")  # el CLI se cierra
    ok, msg = await task
    assert not ok and msg == "Invalid code"


async def test_code_times_out():
    p = Pty()
    s = LoginSession(Eng(), p, checker([]), poll=0.01)
    p.show("https://accounts.example.com/x\r\n")
    await s.wait_url(1)
    ok, msg = await s.send_code("abc", timeout=0.1)
    assert not ok and msg
    s.close()


async def test_url_split_across_reads_is_not_cut():
    p = Pty()
    s = LoginSession(Eng(), p, checker([]))
    p.show("Open: https://accounts.example.com/o/auth?a=1&res")
    await asyncio.sleep(0.05)
    assert s.url is None
    p.show("ponse_type=code\r\n")
    assert await s.wait_url(1) == "https://accounts.example.com/o/auth?a=1&response_type=code"
    s.close()


class DeviceEng:
    """Login por código de dispositivo (Codex): el CLI da un enlace y un código que se escribe en la página."""
    login_url = re.compile(r"https://auth\.example\.com/\S+")
    login_device = re.compile(r"\b[A-Z0-9]{4,5}-[A-Z0-9]{4,6}\b")
    login_keys = ()


async def test_device_code_waits_for_the_code_after_the_url():
    p = Pty()
    s = LoginSession(DeviceEng(), p, checker([]))
    p.show("1. Open this link\r\n   \x1b[94mhttps://auth.example.com/codex/device\x1b[0m\r\n\r\n")
    await asyncio.sleep(0.05)
    assert s.url == "https://auth.example.com/codex/device" and await s.wait_url(0.05) is None  # falta el código
    p.show("2. Enter this one-time code\r\n   \x1b[94mV6JD-GF1DC\x1b[0m\r\n")
    assert await s.wait_url(1) == "https://auth.example.com/codex/device" and s.code == "V6JD-GF1DC"
    s.close()


async def test_device_code_login_is_awaited_without_typing():
    p = Pty()
    s = LoginSession(DeviceEng(), p, checker([False, True]), poll=0.01)
    p.show("https://auth.example.com/codex/device\r\nAB12-CD34E\r\n")
    await s.wait_url(1)
    assert await s.wait_login(timeout=1) == (True, "") and p.written == [] and p.closed


async def test_device_code_still_waiting_or_cli_gone():
    p = Pty()
    s = LoginSession(DeviceEng(), p, checker([]), poll=0.01)
    p.show("https://auth.example.com/codex/device\r\nAB12-CD34E\r\n")
    await s.wait_url(1)
    assert await s.wait_login(timeout=0.05) == (False, "")  # aún no: el navegador sigue a medias
    p.show("Error logging in: device code expired\r\n")
    p.show("")
    ok, msg = await s.wait_login(timeout=1)
    assert not ok and "expired" in msg
