"""Bound subprocess trees and forward their output while they are still running."""
import os
import signal
import subprocess
import threading


def stop_tree(process):
    if process.poll() is not None:
        return
    if os.name == 'nt':
        subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                       capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
    else:
        os.killpg(process.pid, signal.SIGKILL)
    process.wait(timeout=30)


def spawn_options():
    return ({'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt'
            else {'start_new_session': True})


def run_streamed(cmd, *, timeout, cwd=None):
    env = dict(os.environ, PYTHONUNBUFFERED='1', PYTHONIOENCODING='utf-8')
    process = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, encoding='utf-8',
                               errors='replace', **spawn_options())
    output = []

    def forward():
        for line in process.stdout:
            output.append(line)
            print(line, end='', flush=True)

    reader = threading.Thread(target=forward, daemon=True)
    reader.start()
    try:
        code = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        print(f'[TIMEOUT] PID {process.pid} exceeded {timeout}s; stopping its process tree', flush=True)
        stop_tree(process)
        code = 124
    finally:
        if process.poll() is None:
            stop_tree(process)
        reader.join(timeout=10)
        if not reader.is_alive():
            process.stdout.close()
    return subprocess.CompletedProcess(cmd, code, ''.join(output), '')
