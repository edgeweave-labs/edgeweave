"""config/vibe.toml 的讀取與預設值。路徑相對於 repo 根目錄；沒有檔案就用預設。"""
import copy
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PATH = ROOT / "config" / "vibe.toml"

DEFAULTS = {
    "agent": {
        "argv": ["claude", "-p", "--restricted", "--model", "{model}", "--effort", "{effort}", "--output-format", "stream-json", "--verbose",
                 "--strict-mcp-config", "--tools", "{tools}",
                 "--permission-mode", "dontAsk", "--permission-prompts", "none",
                 "--settings", "{settings}", "--append-system-prompt", "{system}", "--max-budget-usd", "{max_budget}"],
        "tools": ["Read", "Write", "Edit", "Glob", "Grep", "Bash"],
        "new_session_argv": ["--session-id", "{session}"],
        "resume_argv": ["--resume", "{session}"],
        "prompt_via": "stdin",
        "model": "sonnet",
        "effort": "medium",
        "env_drop_prefixes": ["CLAUDE_CODE_", "CLAUDECODE", "CLAUDE_PID", "ORCA_"],
    },
    "limits": {"timeout_seconds": 600, "max_turns": 60, "max_budget_usd": 2.0, "check_timeout_seconds": 12.0, "max_fix_attempts": 2,
               "max_concurrent_rounds": 2, "max_fields": 4, "field_idle_seconds": 900},
    "network": {"enabled": False, "tools": ["WebSearch", "WebFetch"]},
    # 型號研究（boardai/）：讀文件、寫型號設定檔草稿。argv 留空＝用 [agent].argv 同一個指令；tools 只有讀網路、讀工作資料夾、寫那一個輸出檔。
    "board_research": {"argv": [], "tools": ["Read", "Glob", "Grep", "Write", "Edit", "WebSearch", "WebFetch"], "model": "sonnet", "effort": "medium",
                       "timeout_seconds": 1500, "max_turns": 150, "max_budget_usd": 5.0, "max_fix_attempts": 1, "max_upload_mb": 10,
                       "max_uploads": 8, "max_urls": 12, "max_prefetch": 4},
    "naming": {"enabled": False, "argv": [], "model": "haiku", "timeout_seconds": 60},
    "field": {"boards": {"epaper": "waveshare-esp32-s3-epaper-1.54g", "c6": "waveshare-esp32-c6-touch-lcd-1.83"}},
}


class ConfigError(ValueError):
    pass


def _merge(base, over, path=""):
    out = copy.deepcopy(base)
    for k, v in over.items():
        if k not in base:
            raise ConfigError("config/vibe.toml 有不認得的欄位：%s%s" % (path, k))
        if isinstance(base[k], dict) and isinstance(v, dict) and base[k]:
            out[k] = _merge(base[k], v, path + k + ".")
        else:
            if type(v) is not type(base[k]) and not (isinstance(base[k], (int, float)) and isinstance(v, (int, float))
                                                    and not isinstance(v, bool)):
                raise ConfigError("config/vibe.toml 的 %s%s 型別不對（要是 %s）" % (path, k, type(base[k]).__name__))
            out[k] = v
    return out


def load(path=None):
    p = Path(path) if path else DEFAULT_PATH
    if not p.exists():
        return copy.deepcopy(DEFAULTS)
    try:
        raw = tomllib.loads(p.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise ConfigError("讀不了 %s：%s" % (p, e)) from None
    cfg = _merge(DEFAULTS, raw)
    argv = cfg["agent"]["argv"]
    if not argv or not all(isinstance(a, str) for a in argv):
        raise ConfigError("agent.argv 要是非空的文字清單")
    for sec, key in (("agent", "tools"), ("network", "tools")):
        if not all(isinstance(t, str) and t for t in cfg[sec][key]):
            raise ConfigError("%s.%s 要是文字清單" % (sec, key))
    br = cfg["board_research"]
    if not all(isinstance(a, str) for a in br["argv"]) or not all(isinstance(t, str) and t for t in br["tools"]):
        raise ConfigError("board_research.argv 和 tools 要是文字清單")
    for k in ("timeout_seconds", "max_turns", "max_upload_mb", "max_uploads", "max_urls"):
        if br[k] <= 0:
            raise ConfigError("board_research.%s 要大於 0" % k)
    if br["max_fix_attempts"] < 0 or br["max_prefetch"] < 0:
        raise ConfigError("board_research.max_fix_attempts 和 max_prefetch 不能是負的")
    if cfg["agent"]["prompt_via"] not in ("stdin", "arg"):
        raise ConfigError("agent.prompt_via 只能是 stdin 或 arg")
    for k in ("timeout_seconds", "max_turns", "max_concurrent_rounds", "max_fields"):
        if cfg["limits"][k] <= 0:
            raise ConfigError("limits.%s 要大於 0" % k)
    if cfg["limits"]["max_fix_attempts"] < 0:
        raise ConfigError("limits.max_fix_attempts 不能是負的")
    return cfg
