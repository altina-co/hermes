# Altina for Hermes

Give your own Hermes a task by voice in the Altina app, and get the answer back there.

You need the Altina app, and Hermes 1.1.0 or later: on Hermes Cloud, or on your own Mac or Linux computer.

## What it does

When you give a task in Altina, this plugin picks it up, runs it in your Hermes, and sends the answer back to the app. One task runs at a time. If Hermes wants your approval for a step, Altina shows you what it wants to do, and you answer "once" or "deny" there. Nothing wider can be allowed from Altina.

If the connection drops or Hermes restarts, it goes on with the same task. When it can't tell what became of a task, it says so, and never starts it a second time.

**A task can do whatever your Hermes can do.** So connect it only to your own Altina account.

## Install it, without a terminal

**In Hermes in your browser (the dashboard)**

1. Open **Hermes Market**, then **Plugins**.
2. Choose **+**, and enter `altina-co/hermes/altina` under **Repository**.
3. Choose **Review repository**, then **Install**. The plugin turns on right away.

**In Hermes Desktop**

1. Open **Capabilities**, then **Plugins** (in newer versions **Hermes Market**, then **Plugins**). If you use several machines, choose the one it's for.
2. Choose **Install from Git**, and enter `altina-co/hermes/altina`.
3. Choose **Review repository**, then **Install**.

Hermes checks the plugin when it's installed. It also says that the plugin isn't reviewed, because it isn't in Hermes's catalog. Give Hermes a minute to start it. If `/altina` isn't known after that, restart Hermes's gateway.

**On your own computer,** also:

- Hermes's API server must be on, with a key. In the file `.env` in Hermes's folder (`~/.hermes`), add a line `API_SERVER_KEY=` followed by at least 16 random characters, then restart Hermes. The plugin uses the key only on that computer.
- The computer must be awake and Hermes running in the background. While it isn't, tasks wait.
- Windows itself isn't supported.

With a terminal: `hermes plugins install altina-co/hermes/altina --enable`

## Connect

Do this in a private chat with your Hermes. It doesn't work in a group.

1. In the Altina app, get a code. It works once, for ten minutes.
2. Type `/altina` and the code. Hermes shows whose Altina account it is.
3. Go on only if you made the code yourself, in your own Altina app, just now. Then type `/altina yes`. To stop, type `/altina no`.
4. Hermes shows a number. Enter it only in your own Altina app. Never tell it to anyone.

An earlier connection stays until the app has confirmed the new one. `/altina` by itself shows how it stands.

If Hermes shows an error after step 2, such as "Submission destination changed", send the same line again in the same chat. That's a known fault of Hermes's own page.

If Hermes restarts between steps 2 and 4, start again with a new code.

## Update

In Hermes, go to **Hermes Market**, then **Plugins**. In the menu (···) at the top right, choose **Check for updates**. Altina then has an **Update** button: choose it. With a terminal: `hermes plugins update altina`. The connection stays.

## Disconnect or uninstall

- **Disconnect:** type `/altina disconnect`, or do it in the Altina app. A task that Hermes is already working on goes on in Hermes until you stop it there.
- **Uninstall:** disconnect first. Then remove the plugin on the same page where you installed it, and restart Hermes's gateway.

## What it sends, and what it keeps

**Sent to `https://mcp.altina.co`, and nowhere else:**

- the code, once, and a name for this Hermes, so you can recognize it in the app: the title or name you gave it in Hermes, its name on Hermes Cloud, or the computer's name;
- how a task is going, and its answer, cut at 4,000 characters;
- the command and description of a step that needs your approval, and what Hermes asks you about a task;
- the plugin's version.

**Never sent:** your other chats, Hermes's memory, your files, or any of Hermes's keys. An answer can of course contain what you asked for, such as a line from a file. There are no statistics and no tracking.

**Kept on your Hermes,** in the plugin's own folder, readable only by its owner: the key for the connection and whose account it is, the task in hand, and the ids of the last 100 tasks. The plugin writes no code, key, number, task or answer to a log. What you type in a chat stays in that chat's history, the code included, but by then it's used up.

**In the background,** while Hermes runs, the plugin keeps asking Altina whether there's a task. Nothing has to reach your Hermes from outside.

## Good to know

- One Hermes at a time can be connected to an Altina account.
- Only Hermes's default profile, with its API server on the usual port (8642).
- If the connection drops at the moment Altina hands over a task, that task is lost. Altina says it isn't sure about it, and goes on.
- If Hermes asks you something while it works on a task, Altina tells you, and your answer goes back to it. Hermes waits 90 seconds, unless you set another time, and then goes on without one.

Safety: [SECURITY.md](SECURITY.md). License: [MIT](LICENSE).

## For developers

No dependencies beyond Python and Hermes's SDK. The tests bring stand-ins for Altina and Hermes and need only pytest:

```
python -m pytest tests
```

`tests/real_hermes.py` runs the plugin in a real, throwaway Hermes, with a stand-in for Altina. Its first lines say how, and what's real in it.

| File | What's in it |
|---|---|
| `altina/__init__.py` | What Hermes loads: `/altina`, and who may type it |
| `altina/pairing.py` | Connecting, with a yes on both sides |
| `altina/show.py` | Makes names from outside harmless to show |
| `altina/worker.py` | Takes a task, runs it once, reports it |
| `altina/hermes.py` | The calls to Hermes's own API server |
| `altina/store.py` | The files, and the lock that lets one process ask for tasks |
| `altina/wire.py` | One HTTP request: no redirects, no proxies, only Altina's address |
