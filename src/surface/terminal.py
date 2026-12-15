"""The terminal on the gateway's socket. It lives in `surface/terminals/` by job (the
allowlist, tmux, the session records, the socket); this module re-exports what the rest of
the surface imports, so no caller names the package."""

from __future__ import annotations

from surface.terminals.records import (
    PASTE_DIR,
    SESSIONS_FILE,
    _forget,
    _records,
    _remember,
    _resume_args,
    restore_sessions,
)
from surface.terminals.serve import (
    MAX_PASTE_BYTES,
    Attachment,
    _listing,
    _pump,
    _sessions_frame,
    serve,
)
from surface.terminals.table import (
    CUSTOM_KEY_RE,
    DEFAULT_TABLE,
    SHELLS,
    TerminalError,
    _expand_home,
    _user_table_path,
    add_custom_terminal,
    load_table,
    remove_custom_terminal,
)
from surface.terminals.tmux import (
    ACTIVE_WITHIN_S,
    CLAUDE_KEYS,
    SESSION_ID_OPTION,
    SESSION_RE,
    SHELL_PROGRAMS,
    SKIP_PERMISSIONS_FLAG,
    STATE_OPTION,
    SUBAGENT_MAX_S,
    TMUX_CONF,
    USER_BIN,
    _argv_for,
    _child_env,
    _create_session,
    _desktop_env,
    _list_sessions,
    _listed_sessions,
    _tmux,
    active_sessions,
    answer_held_message,
    background_sessions,
    effective_state,
    has_subagents,
    held_message_keys,
    read_held_message,
    runs_shell,
)

__all__ = [
    "ACTIVE_WITHIN_S", "Attachment", "CLAUDE_KEYS", "CUSTOM_KEY_RE", "DEFAULT_TABLE",
    "MAX_PASTE_BYTES", "PASTE_DIR", "SESSIONS_FILE", "SESSION_ID_OPTION", "SESSION_RE",
    "SHELLS", "SHELL_PROGRAMS", "SKIP_PERMISSIONS_FLAG", "STATE_OPTION", "SUBAGENT_MAX_S",
    "TMUX_CONF", "TerminalError", "USER_BIN", "_argv_for", "_child_env", "_create_session",
    "_desktop_env", "_expand_home", "_forget", "_list_sessions", "_listed_sessions", "_listing",
    "_pump", "_records", "_remember", "_resume_args", "_sessions_frame", "_tmux",
    "_user_table_path", "active_sessions", "add_custom_terminal", "answer_held_message",
    "background_sessions", "effective_state", "has_subagents", "held_message_keys",
    "load_table", "read_held_message", "remove_custom_terminal", "restore_sessions", "runs_shell", "serve",
]
