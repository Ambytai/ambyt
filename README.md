# Ambyt

A Claude Code plugin that keeps your local domain-awareness skill up to date.

## Install

```
/plugin marketplace add Ambytai/ambyt
/plugin install ambyt@ambyt-ai
```

When the Claude desktop app warns that the plugin "may include components that run code", choose **Continue**: the skill runs small local scripts to sync.

Then sign in. The plugin brings its own connector, so there is nothing to add by hand. Each route below opens the same sign-in page in your browser: use the email your invitation went to, and choose **Sign up** the first time (later, **Sign in**).

- **Claude Code (terminal):** run `/mcp`, pick the `ambyt` server and choose **Authenticate**.
- **Claude desktop app, Code tab:** in a Code session, type `/mcp` and choose **Connect** next to ambyt.
- **claude.ai, and Claude Desktop or Cowork chat:** open the plugin's **Connectors** tab. If the connector says *Not added*, choose **Add**, then **Connect**. On a Team or Enterprise plan, an Owner adds the connector for the organization first; each member then connects with their own account.

If you already added this connector in Claude Code by hand at the same address, that entry keeps working and you can skip the sign-in.

## Cowork setup

In Cowork, code runs in a sandbox that blocks outbound network by default, so the sync needs the data host allowed:

Settings -> Capabilities -> Code execution -> *Allow network egress* -> *Additional allowed domains* -> add `api.ambyt.ai` (keep "Package managers only"). Then start a new session.

Without this, the sync reports that network egress is blocked.
