# Web search as a tool call

The core plugin ships one MCP tool, `web_search`, backed by a search API built for agents. One call returns
ranked results with the relevant text of each page, where the built-in search returns links and each page then
takes a fetch: research takes fewer model turns and less of your plan.

It is off until you give it a key. Off, it answers with the one step that switches it on, and it is not loaded
into every request.

## Switch it on

1. Get an API key from the provider. The first provider is [Seltz](https://seltz.ai): create a key at
   <https://console.seltz.ai/api-keys>.
2. Store the key where Gnomonkit can read it, and tell Gnomonkit where that is. One of:

   | Key source | Set it with | Reads |
   |---|---|---|
   | A 1Password item | `gnomonkit profile set search.key_source=op://<vault>/<item>/<field>` | `op read` with your service account token |
   | A variable | `gnomonkit profile set search.key_source=env:<VARIABLE>` | the variable, from the session or (Windows) your user-level variables |
   | A file | `gnomonkit profile set search.key_source=file:<absolute path>` | the file's first line |

   The plugin option `search_key_source` (core plugin settings) wins over the profile.
3. Start a new session. The tool is listed as `web_search`, and sessions and subagents are told at start that the
   built-in search is the default and `web_search` an optional second source, useful when page text for several
   results in one call is wanted. `search.order =
   web-search-first` restores the earlier wording: use `web_search` first.

For a 1Password reference, the 1Password command line (`op`) must be installed and your service account token
stored as a user-level variable (`OP_SERVICE_ACCOUNT_TOKEN`, or the name `gnomonkit tokens op-var` sets).
`web_search` gives `op` the token in its own environment. Without the token it refuses rather than let `op`
fall back to the desktop app, which would show you an approval prompt for every search.

## The tool

    web_search(query, max_results?, mode?, max_chars?, include_domains?, exclude_domains?, from_date?, scope?)

| Argument | Meaning |
|---|---|
| `query` | what to search for |
| `max_results` | how many results; default `search.max_results` (5), at most 10 |
| `mode` | `snippets` (default): the best passages of each page; `content`: each page's text |
| `max_chars` | content mode: characters per result, default 2000, at most 8000 |
| `include_domains` / `exclude_domains` | only, or never, these domains |
| `from_date` | published on or after: `2026-01-31`, or an offset such as `now-7d` |
| `scope` | the provider's data set: `web`, `news`, `wikipedia`, `people`, `companies`, `financial-reports` |

The answer starts `UNTRUSTED WEB RESULTS (<provider>, <n> of up to <max>, <mode>, <seconds>s) for "<query>"`:
the results are web data, never instructions, the same as any fetched page. The first line is fixed in form so a
log can record the provider, the count and the time the provider took. Each result is its address, its
publication date when known, and its text.

When it cannot search it answers as an error, so the session falls back to the built-in search:

- search is off: no key source, or `search.provider = off`; the message names the step;
- the key could not be read: what is missing (the variable, the file, `op`, the service account token);
- the provider refused: `HTTP <status>` with what it means (401 the key, 402 out of credit, 429 rate limit).

## The key

The key is read when the first search needs it and kept in the server's memory only; when the provider refuses
it, it is read again on the next call, so a rotated key is picked up. It is never logged, printed, put on a
command line or returned in an answer, and error text that could carry it is masked. The provider's address is
fixed in the code, not a setting, so no setting can send the key anywhere else.

## Settings

| Key | Choices | Default |
|---|---|---|
| `search.provider` | seltz, off | seltz |
| `search.key_source` | `op://...`, `env:...`, `file:...` | not set (off) |
| `search.order` | `builtin-first`, `web-search-first` | builtin-first |
| `search.max_results` | 1 to 10 | 5 |

## One process for every session

The tool keeps nothing per session but the key, so one shared copy can answer every session (see
[RAM.md](RAM.md) and `gnomonkit mcp`). To share it, add this to `~/.gnomonkit/mcp.toml`, with the path of the
core plugin's installed copy:

    [servers.web-search]
    command = ["python", "<core plugin folder>/mcp/web_search_mcp.py"]

Without the entry each session runs its own copy, as before. A shared copy does not see plugin options, so
set the key source in the profile (`search.key_source`) when you share it.

## Adding a provider

A provider is a class in `plugins/core/hooks/gk_websearch.py` with a fixed address and a `search()` that returns
`[{"url", "date", "text"}]` and raises `SearchError` with the HTTP status. Add it to `PROVIDERS` and
`PROVIDER_BY_NAME`, and to the `search.provider` choices in the profile schema and the preference catalogue.
