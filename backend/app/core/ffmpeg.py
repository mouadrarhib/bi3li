import subprocess


def run_ffmpeg_tool(
    command: list[str], *, timeout: float, start_new_session: bool = False
) -> bytes:
    return subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=timeout,
        start_new_session=start_new_session,
        check=True,
    ).stdout
