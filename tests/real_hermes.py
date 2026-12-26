"""The plugin in the real Hermes, with a stand-in for Altina. By hand only, not part of the tests:

    HERMES_HOME=<a throwaway folder with the plugin installed and enabled, and an API_SERVER_KEY in .env> \
        <Hermes's own python> tests/real_hermes.py

Real: Hermes's plugin loader and SDK, its dispatch of /altina with a chat's identity, its gateway process with the
worker in it, and its API server. Not real: Altina, the chats (only their identity is set), and any run: no task is
given, so no model is asked. It rewrites Altina's address in the installed copy, so never use it on a Hermes you keep.
"""

import os
import re
import subprocess
import sys
import time
from pathlib import Path

import standins

HOME = Path(os.environ["HERMES_HOME"])


def until(check, seconds, what):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end, f"took too long: {what}"
        time.sleep(0.2)
    print("ok:", what)


def main():
    assert not (HOME / "plugin-data" / "altina").exists(), "remove plugin-data/altina first"
    altina = standins.Altina()
    wire = HOME / "plugins" / "altina" / "wire.py"
    wire.write_text(re.sub('^ALTINA = .*$', f'ALTINA = "{altina.url}"', wire.read_text(), flags=re.M))
    log = open(HOME / "gateway-test.log", "w")
    gateway = subprocess.Popen([str(Path(sys.executable).parent / "hermes"), "gateway", "run"], stdout=log, stderr=log)
    try:
        import hermes_sdk
        assert "without_hermes" not in hermes_sdk.__file__
        from hermes_cli.env_loader import load_hermes_dotenv
        load_hermes_dotenv()  # as every Hermes process does when it starts
        from gateway.session_context import clear_session_vars, set_session_vars
        from hermes_cli.plugin_command_dispatch import invoke_plugin_command
        from hermes_cli.plugins import discover_plugins, get_plugin_command_handler, resolve_plugin_command_result

        discover_plugins()

        def say(text, platform="local", chat_type="dm", command="altina"):
            key = f"agent:main:{platform}:{chat_type}:1"
            tokens = set_session_vars(platform=platform, chat_id="1", chat_type=chat_type, session_key=key, session_id="s1")
            try:
                handler = get_plugin_command_handler(command)
                return str(resolve_plugin_command_result(invoke_plugin_command(
                    handler, text, source=None, session_id="s1", session_key=key, platform=platform)))
            finally:
                clear_session_vars(tokens)

        def shown(title, text):
            print(f"--- {title}\n{text}\n")
            return text

        shown("status", say(""))
        assert "private chat" in shown("in a Telegram group", say(standins.CODE, "telegram", "group"))
        assert not altina.seen
        assert "Kim B." in shown("the code, in a private Telegram chat", say(standins.CODE, "telegram"))
        print("the name for the app:", altina.seen[0][2]["where"])
        assert "in this chat" in say("yes")
        assert altina.number_shown() is None
        said = shown("yes", say("yes", "telegram"))
        assert altina.number_shown() in said
        until(lambda: altina.paths("next"), 20, "asks whether the app has confirmed (403)")
        assert not (HOME / "plugin-data").exists() or not list((HOME / "plugin-data").rglob("key.json"))
        assert altina.enter_number()
        until(lambda: list(HOME.rglob("key.json")), 20, "the key is written after the number")
        until(lambda: any(s[2]["wait"] == 25 for s in altina.paths("next")), 25,
              "the gateway, another process, finds Hermes's API server ready and asks for tasks")
        assert "API server" not in shown("status", say(""))
        shown("disconnect", say("", command="altina-disconnect"))
        assert not altina.keys and not list(HOME.rglob("key.json"))
        print("ok: everything")
    finally:
        gateway.terminate()
        try:
            gateway.wait(30)
        except subprocess.TimeoutExpired:
            gateway.kill()
        altina.close()


if __name__ == "__main__":
    main()
