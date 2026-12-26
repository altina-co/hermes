# Security

## Report a problem

Please don't open a public issue. Use **Report a vulnerability** on this repository's **Security** page.

## What protects you

- **A yes on both sides.** Hermes shows whose account a code belongs to before anything is connected, and the app asks for the number that only your Hermes shows. No task is taken before that. What waits for your yes is kept only in memory, for ten minutes.
- **Only typed, only in private.** `/altina` refuses group chats, channels, scheduled jobs and scripts. Hermes doesn't run slash commands from what its model writes.
- **Once.** A task is written down before it starts, and Hermes gets the same id for it every time.
- **Approvals stay narrow.** Only "once" or "deny" is passed on, only for the step you were shown, in that run.
- **One address.** The plugin talks only to `https://mcp.altina.co` and to Hermes's API server on the same machine. It follows no redirects.

## What it can't protect you from

- **Someone who gets you to type their code, and to tell them the number.** Their account could then give your Hermes tasks. Go on only with a code you made yourself, just now, and never tell anyone the number.
- **An agent with a terminal on its own machine** can in the end do anything there: read this plugin's key, change its files, or operate Hermes's own chat window and type `/altina` itself. Hermes's approvals are what stands in between. Don't turn them off for a Hermes that reads messages or web pages from strangers.
- **Other people you let into your private chats with Hermes.** Whoever may give that Hermes commands can also connect it.
- **A task itself.** It has all the rights your Hermes has.
