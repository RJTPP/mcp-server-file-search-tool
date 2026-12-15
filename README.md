# MCP Server - File Search Tool 🗂️

An [MCP](https://modelcontextprotocol.io) server that lets an AI app **list, find, search and read files** in the folders you choose. It searches inside **PDF, Word, PowerPoint and Excel** files as well as text, and it can't change anything.

Ask things like:

- "Which of my contracts mention a notice period, and on what page?"
- "Find the report I edited most recently and summarise it."
- "Where in this project is the port number set?"

## Tools

| Tool | What it does |
| --- | --- |
| `files_list` | Shows a folder as a tree. |
| `files_find` | Finds files by name, such as `*.pdf` or `docs/**/*.md`. Can sort by most recently changed. |
| `files_search` | Searches inside files, like `grep`. Results show line numbers and the page, slide or sheet. |
| `files_read` | Reads a file with line numbers, in parts if it is long, or only certain pages. |

## Setup

### Let your agent install it

Paste this into Claude Code, Codex, Cursor or any other agent:

```text
Install https://github.com/RJTPP/mcp-server-file-search-tool as a local MCP server named "file-search" for all my projects, sharing ~/Documents.
```

### Install it yourself

You need [uv](https://docs.astral.sh/uv/getting-started/installation/). It downloads everything else, including Python.

In the examples below, replace `~/Documents` and `~/Projects` with the folders you want to share. You can list as many as you like.

#### Claude Desktop

Open **Settings → Developer → Edit Config** and add this to `claude_desktop_config.json`. Then quit and reopen Claude Desktop.

```json
{
  "mcpServers": {
    "file-search": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/RJTPP/mcp-server-file-search-tool",
        "mcp-server-file-search-tool",
        "~/Documents",
        "~/Projects"
      ]
    }
  }
}
```

If the app can't find `uvx`, replace `"uvx"` with its full path. `which uvx` (macOS, Linux) or `where uvx` (Windows) shows it.

#### Claude Code

```bash
claude mcp add --scope user file-search -- uvx --from git+https://github.com/RJTPP/mcp-server-file-search-tool mcp-server-file-search-tool ~/Documents ~/Projects
```

#### Codex

```bash
codex mcp add file-search -- uvx --from git+https://github.com/RJTPP/mcp-server-file-search-tool mcp-server-file-search-tool ~/Documents ~/Projects
```

#### Other apps

Any app that can start a local (stdio) MCP server can use the same command and arguments.

## Options

Add these after the folders:

| Option | Meaning |
| --- | --- |
| `name=/path` | Shares a folder under another name, such as `work=~/Documents/2026`. |
| `--show-hidden` | Allows files and folders whose names start with `.`. Secrets stay blocked. |
| `--hide NAME` | Blocks files or folders with this name completely, such as `--hide "*.sqlite"`. A name, not a path. Repeatable. |
| `--skip NAME` | Leaves a name out of listings and searches. The file can still be read directly. Repeatable. |
| `--max-output CHARS` | The most characters of results in one answer. Notes are added on top. Default: 30000. |
| `--time-limit SECONDS` | The most seconds one request may take. Default: 15. |

## What it can read

| Files | Notes |
| --- | --- |
| Text and code | UTF-8, UTF-16 with a byte order mark, and Windows-1252. Lines over 1,000 characters are split. |
| PDF | By page. A phrase is found even when it continues on the next line. Scanned pages have no text, and the server says so. |
| Word (`.docx`) | Text, tables, footnotes and tracked additions. Not headers, footers or comments. |
| PowerPoint (`.pptx`) | Text, tables and speaker notes. Not charts or SmartArt. |
| Excel (`.xlsx`, `.xlsm`) | Cell values by sheet and row. Formulas show their last saved result, or the formula itself when no result was saved. |

Files with a password and the older `.doc`, `.ppt` and `.xls` formats can't be read. The limits are 50 MB for documents and 20 MB for text files.

## Safety

- **Only your folders.** Each path is resolved to its real location, which must be inside a shared folder. `..` and links that lead outside are refused. A whole disk, or a folder such as `/Users` that holds everyone's files, can't be shared.
- **Read-only.** There is no tool that writes, moves or deletes.
- **Common secrets are always blocked,** such as `.env` files, private keys, `credentials.json`, password databases, and folders such as `.ssh` and `.aws`. This goes by [a list of names](src/mcp_server_file_search_tool/paths.py), so it can't catch everything: a password inside `notes.txt` is not noticed. Use `--hide` to add names.
- **Hidden files are blocked** unless you use `--show-hidden`.
- **App data is blocked** if you share your whole home folder: `~/Library` on macOS and `AppData` on Windows. It is still better to share specific folders.
- **Bad files can't take over your computer.** File work runs in a separate process that is stopped when it uses more than 1 GB of memory or runs past the time limit. The file that caused it is then skipped.
- **Local only.** It talks only to the app that started it. It opens no port and sends nothing over the network itself.

What the AI reads goes to the AI service your app uses, so share only folders you are comfortable with. A file can also contain text written to mislead an AI. The server marks file content as data, not instructions, but that is not a guarantee.

Don't share a folder that people you don't trust can write to.

## Upgrading from 0.1

Version 1.0 is a full rewrite and is not compatible with 0.1. `config.json` is no longer used: give the folders and options in the start command instead. The seven old tools are replaced by the four above. Path masking is gone, because paths now start with the shared folder's name and never show where it is on your disk.

## Development

```bash
uv sync
uv run python -m unittest
```

To try a local copy in an app, use `uv` as the command with the arguments `--directory /path/to/this/folder run mcp-server-file-search-tool ~/Documents`.

Tested on macOS with Python 3.11, 3.12 and 3.14. Windows and Linux have not been tested.

## License

[MIT](LICENSE)
