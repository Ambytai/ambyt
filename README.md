# Ambyt

A Claude Code plugin that keeps your local domain-awareness skill up to date.

## Install

```
/plugin marketplace add Ambytai/ambyt
/plugin install ambyt@ambyt-ai
```

Then sign in. The plugin brings its own connector, so there is nothing to add by hand:

- **Claude Code:** run `/mcp`, pick the `ambyt` server and choose **Authenticate**. A browser opens; sign in with the email your invitation went to.
- **Claude Desktop, claude.ai and Cowork:** open the plugin's **Connectors** tab. If the connector says *Not added*, choose **Add**, then **Connect**, and sign in the same way. On a Team or Enterprise plan, an Owner adds the connector for the organization first; each member then connects with their own account.

If you already added this connector in Claude Code by hand at the same address, that entry keeps working and you can skip the sign-in.

## Cowork setup

In Cowork, code runs in a sandbox that blocks outbound network by default, so the sync needs the data host allowed:

Settings -> Capabilities -> Code execution -> *Allow network egress* -> *Additional allowed domains* -> add `api.ambyt.ai` (keep "Package managers only"). Then start a new session.

Without this, the sync reports that network egress is blocked.
