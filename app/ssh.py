import asyncio

import asyncssh


class SSHError(Exception):
    pass


class SSH:
    """Conexión SSH compartida con el host; se rehace sola si se cae."""

    def __init__(self, host: str, user: str, key: str, known_hosts: str, port: int = 22):
        self.host, self.user, self.key, self.known_hosts, self.port = host, user, key, known_hosts, port
        self._conn = None
        self._lock = asyncio.Lock()

    async def conn(self):
        async with self._lock:
            if self._conn is None or self._conn.is_closed():
                try:
                    self._conn = await asyncio.wait_for(asyncssh.connect(
                        self.host, port=self.port, username=self.user, client_keys=[self.key],
                        known_hosts=self.known_hosts, keepalive_interval=30), 10)
                except (OSError, ValueError, asyncssh.Error, asyncio.TimeoutError) as e:
                    raise SSHError(f"no conecta por SSH: {e}") from e
            return self._conn

    async def run(self, cmd: str, timeout: float = 15, input: str | None = None) -> str:
        """`input` va por la entrada estándar (para secretos: así no salen en la lista de procesos del host)."""
        c = await self.conn()
        try:
            r = await asyncio.wait_for(c.run(cmd, check=False, input=input), timeout)
        except asyncio.TimeoutError as e:
            raise SSHError(f"tiempo agotado ({timeout:.0f} s): {cmd.strip().splitlines()[0][:60]}") from e
        except asyncssh.Error as e:
            raise SSHError(str(e)) from e
        return r.stdout or ""

    async def process(self, cmd: str, **kw):
        c = await self.conn()
        try:
            return await c.create_process(cmd, **kw)
        except asyncssh.Error as e:
            raise SSHError(str(e)) from e


class RemoteProc:
    """Un proceso de larga duración en el host (un turno de un CLI de IA): líneas de salida, parar y esperar."""

    PID_WAIT = 10  # segundos que se espera al PID si piden parar antes de que llegue

    def __init__(self, ssh: SSH, proc):
        self.ssh, self.proc = ssh, proc
        self.pid: int | None = None
        self._pid_seen = asyncio.Event()
        self._err = asyncio.create_task(proc.stderr.read())

    @classmethod
    async def spawn(cls, ssh: SSH, cmd: str, input: str | None = None) -> "RemoteProc":
        """`input` se escribe en su stdin y se cierra (secretos: así no salen en la lista de procesos del host)."""
        proc = await ssh.process(cmd)
        if input:
            proc.stdin.write(input)
        proc.stdin.write_eof()
        return cls(ssh, proc)

    async def lines(self):
        async for line in self.proc.stdout:
            if self.pid is None and line.startswith("PID:"):
                self.pid = int(line[4:].strip())
                self._pid_seen.set()
                continue
            yield line
        self._pid_seen.set()  # se acabó la salida: ya no llegará

    async def stop(self) -> None:
        if not self.pid:
            # Sin PID aún: cerrar el canal podría dejar el CLI vivo en el host, así que se espera a que llegue
            try:
                await asyncio.wait_for(self._pid_seen.wait(), self.PID_WAIT)
            except asyncio.TimeoutError:
                pass
        if self.pid:
            await self.ssh.run(f"kill -INT {self.pid} 2>/dev/null; sleep 3; kill -TERM {self.pid} 2>/dev/null; true")
        else:
            self.proc.close()

    async def wait(self):
        r = await self.proc.wait(check=False)
        return r.exit_status, await self._err
