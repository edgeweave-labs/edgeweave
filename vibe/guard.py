"""vibe agent 的工具層權限檢查（Claude Code 的 PreToolUse hook）。

提示詞不算數：每一次工具呼叫在執行前都經過這裡，不合規矩就擋下。規則（root＝工作區根目錄，app＝小專案名）：
- 寫檔（Write／Edit／MultiEdit／NotebookEdit）：真實路徑必須在 root/<app>/ 之內（root＝工作區，app 是裡面自己的 git repo，不是平台 repo），而且不在 .vibe/（工作台的紀錄）或 .git/（版本由工作台 commit）裡。
- 讀檔（Read／Glob／Grep）：只能在 root 之內；不能讀 hub.json（有連線金鑰）、.git、別的小專案的 .vibe。
- Bash：只准「一個」bin/weave 指令；不准任何 shell 的組合、重新導向、變數展開；子指令只有
  doctor／vibe／icon，加上試跑裝置帶來的（vibe/trials.py 的 commands，工作台放在環境變數 EW_VIBE_COMMANDS）；不准 --hub-file（連線由環境變數指定）；輸出檔（-o）只能放在 out/vibe/<app>/。
- 其他工具（上網、子 agent…）一律拒絕；hook 帶 --network（[network] enabled）時多放行 WebSearch、不連內網的 WebFetch、
  以及輸出在 <app>/assets/ 的 bin/weave fetch。
這個檔案同時可以當 hook 執行（`python3 vibe/guard.py`，stdin 是 hook 的 JSON，環境變數 EW_VIBE_ROOT、EW_VIBE_APP、EW_VIBE_COMMANDS、EW_VIBE_READ）。
出任何錯都當作拒絕（fail-closed）。
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))   # 當 hook 執行時也找得到 cli.fetch

WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
WEAVE_SUBS = {"doctor", "vibe", "icon"}
VIBE_SUBS = {"check", "designs", "choice", "needs", "title"}
APP_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}\Z")
SECRET_NAMES = {"hub.json", ".env", "id_rsa", "id_ed25519"}
CODE_READABLE = ("AGENTS.md", ".agents", "build/gen", "examples", "boards")   # 平台 repo 裡 agent 可以讀的部分（工作區和平台 repo 分開時）
SHELL_META = ";|&<>(){}$`\\!#*?[]~"


class Deny(Exception):
    pass


def _real(p):
    """真實路徑；檔案還不存在就把最近的、已存在的上層解開（擋 symlink 跳出去）。"""
    p = os.path.abspath(p)
    tail = []
    while not os.path.lexists(p):
        p, last = os.path.split(p)
        tail.append(last)
        if p in ("", os.sep):
            break
    return os.path.join(os.path.realpath(p), *reversed(tail))


def _inside(path, base):
    return path == base or path.startswith(base.rstrip(os.sep) + os.sep)


class Guard:
    def __init__(self, root, app, network=False, code_root=None, commands=None, readable=()):
        self.commands = dict(commands or {})             # vibe.trials.Trials.commands
        self.readable = [os.path.realpath(d) for d in readable]
        self.network = bool(network)
        if not APP_RE.match(app or ""):
            raise Deny("小專案名稱不合法：%r" % (app,))
        self.root = os.path.realpath(root)
        self.code_root = os.path.realpath(code_root) if code_root else None
        self.app = app
        self.app_dir = os.path.join(self.root, app)
        self.out_dir = os.path.join(self.root, "out", "vibe", app)

    # ------------------------------------------------------------------ 路徑

    def _resolve(self, p):
        if not isinstance(p, str) or not p or "\x00" in p:
            raise Deny("路徑不合法")
        if p.startswith("~"):
            raise Deny("不能用 ~ 開頭的路徑：%s" % p)
        return _real(p if os.path.isabs(p) else os.path.join(self.root, p))

    def check_write(self, p):
        r = self._resolve(p)
        if not _inside(r, self.app_dir):
            raise Deny("只能寫 %s/ 裡的檔案，不能寫 %s" % (self.app, p))
        top = os.path.relpath(r, self.app_dir).split(os.sep)[0]
        if top in (".vibe", ".git"):
            raise Deny("%s/%s 是工作台自己的%s，不能寫" % (self.app, top, "紀錄" if top == ".vibe" else "版本庫（commit 由工作台做）"))
        return r

    def check_read(self, p):
        r = self._resolve(p)
        if self.code_root and self.code_root != self.root and any(_inside(r, os.path.join(self.code_root, c)) for c in CODE_READABLE):
            return r                                   # 平台的說明、範例、板子描述：唯讀
        if any(_inside(r, d) for d in self.readable):
            return r
        if not _inside(r, self.root):
            raise Deny("只能讀這個 repo 裡的檔案，不能讀 %s" % p)
        parts = os.path.relpath(r, self.root).split(os.sep)
        if os.path.basename(r) in SECRET_NAMES:
            raise Deny("%s 含有連線金鑰，不能讀" % os.path.basename(r))
        if ".git" in parts:
            raise Deny("不能讀 .git")
        if len(parts) > 1 and parts[1] == ".vibe":
            raise Deny("%s/.vibe 是工作台的紀錄，不能讀" % parts[0])
        return r

    def check_out(self, p):
        """weave 指令的輸出檔：只能放在 out/vibe/<app>/ 或 <app>/（不是 .vibe、.git）裡。"""
        r = self._resolve(p)
        if _inside(r, self.out_dir):
            return r
        if _inside(r, self.app_dir) and os.path.relpath(r, self.app_dir).split(os.sep)[0] not in (".vibe", ".git"):
            return r
        raise Deny("輸出檔只能放在 out/vibe/%s/ 或 %s/，不能放 %s" % (self.app, self.app, p))

    # ------------------------------------------------------------------ Bash

    @staticmethod
    def split_command(cmd):
        """把一行指令拆成 argv。任何 shell 的組合、重新導向、變數／指令展開都直接拒絕。
        只認得單引號與雙引號包起來的字；雙引號裡不准有 $ ` \\ 。"""
        if not isinstance(cmd, str) or not cmd.strip():
            raise Deny("沒有指令")
        argv, cur, have = [], [], False
        i, n = 0, len(cmd)
        while i < n:
            c = cmd[i]
            if c in "\n\r\x00":
                raise Deny("不准多行或換行的指令")
            if c == "'":
                j = cmd.find("'", i + 1)
                if j < 0:
                    raise Deny("單引號沒有收尾")
                cur.append(cmd[i + 1:j])
                have = True
                i = j + 1
                continue
            if c == '"':
                j = i + 1
                while j < n and cmd[j] != '"':
                    if cmd[j] in "$`\\\n\r":
                        raise Deny("雙引號裡不准有 $、`、\\（不做任何展開）")
                    j += 1
                if j >= n:
                    raise Deny("雙引號沒有收尾")
                cur.append(cmd[i + 1:j])
                have = True
                i = j + 1
                continue
            if c in " \t":
                if have:
                    argv.append("".join(cur))
                    cur, have = [], False
                i += 1
                continue
            if c in SHELL_META:
                raise Deny("不准 shell 的組合、重新導向與展開（%r）；一次只能跑一個 bin/weave 指令" % c)
            cur.append(c)
            have = True
            i += 1
        if have:
            argv.append("".join(cur))
        if not argv:
            raise Deny("沒有指令")
        return argv

    def check_bash(self, cmd):
        argv = self.split_command(cmd)
        exe = argv[0]
        ok_exe = {"bin/weave", "./bin/weave", os.path.join(self.root, "bin", "weave")}
        if exe not in ok_exe:
            raise Deny("只能執行 bin/weave 的子指令，不能執行 %s" % exe)
        args = [a for a in argv[1:] if a != "--json"]
        if any(a == "--hub-file" or a.startswith("--hub-file=") for a in args):
            raise Deny("不能指定 --hub-file：連線已經由環境指定好了")
        subs = WEAVE_SUBS | set(self.commands)
        if not args or (args[0] not in subs and not (self.network and args[0] == "fetch")):
            raise Deny("bin/weave 只准用這些子指令：%s（要的是 %s）" % ("、".join(sorted(subs)), args[0] if args else "沒有子指令"))
        sub, rest = args[0], args[1:]
        if sub == "fetch":
            return self._check_fetch(rest, argv)
        if sub == "vibe":
            if not rest or rest[0] not in VIBE_SUBS:
                raise Deny("bin/weave vibe 只准用：%s" % "、".join(sorted(VIBE_SUBS)))
            self._check_out_flags(rest[1:])
            if rest[0] == "designs":                    # 設計圖要是這個小專案自己的 out 裡的檔案
                for i, a in enumerate(rest):
                    if a == "--option" and i + 3 < len(rest):
                        for part in rest[i + 3].split(","):
                            if part:
                                self.check_out(part)
            return argv
        if sub == "icon":
            self._check_out_flags(rest)
            pos, skip = [], False
            for a in rest:
                if skip:
                    skip = False
                elif a in ("-o", "--output", "--out"):
                    skip = True
                elif a.startswith("-"):
                    continue
                else:
                    pos.append(a)
            if len(pos) != 1:
                raise Deny("bin/weave icon 要剛好一個圖檔：%s/assets/<檔名>" % self.app)
            if not _inside(self._resolve(pos[0]), self.app_dir):
                raise Deny("輸入圖檔要在 %s/ 裡：%s" % (self.app, pos[0]))
            return argv
        rule = self.commands.get(sub, {})
        no = next((a for a in rest if a in rule.get("refuse", ())), None)
        if no:
            raise Deny("bin/weave %s %s 不准" % (sub, no))
        self._check_out_flags(rest, need_out=bool(rule.get("out")))
        if "file" in rule:
            pos, skip = [], False
            for a in rest:
                if skip:
                    skip = False
                elif a in ("-o", "--output", "--out", *rule.get("values", ())):
                    skip = True
                elif not a.startswith("-"):
                    pos.append(a)
            if len(pos) > rule["file"] and not _inside(self._resolve(pos[rule["file"]]), self.root):
                raise Deny("要讀的檔案要在這個 repo 裡：%s" % pos[rule["file"]])
        return argv

    def _check_url(self, url):
        from cli.fetch import check_url, FetchError       # 內網判斷只用這一份；解析失敗＝拒絕
        try:
            check_url(url)
        except FetchError as e:
            raise Deny("不能連這個網址：%s" % e)
        except Exception as e:  # noqa: BLE001
            raise Deny("網址檢查出錯，一律拒絕：%s" % e)

    def _check_fetch(self, rest, argv):
        """網路模式：bin/weave fetch <url> -o <自己>/assets/<檔>。"""
        if not self.network:
            raise Deny("沒有開啟上網，不能用 weave fetch")
        pos, out, i = [], None, 0
        while i < len(rest):
            a = rest[i]
            if a in ("-o", "--out"):
                if i + 1 >= len(rest) or out is not None:
                    raise Deny("-o 要剛好一個檔案")
                out = rest[i + 1]
                i += 2
                continue
            if a.startswith("--out="):
                out = a.split("=", 1)[1]
            elif a.startswith("-"):
                raise Deny("weave fetch 不認得的旗標：%s" % a)
            else:
                pos.append(a)
            i += 1
        if len(pos) != 1 or out is None:
            raise Deny("用法：bin/weave fetch <網址> -o %s/assets/<檔名>" % self.app)
        self._check_url(pos[0])
        r = self._resolve(out)
        if not _inside(r, os.path.join(self.app_dir, "assets")) or r == os.path.join(self.app_dir, "assets"):
            raise Deny("下載的檔案只能放在 %s/assets/，不能放 %s" % (self.app, out))
        return argv

    def _check_out_flags(self, args, need_out=False):
        seen = False
        i = 0
        while i < len(args):
            a = args[i]
            if a in ("-o", "--output", "--out"):
                if i + 1 >= len(args):
                    raise Deny("%s 後面要接檔案" % a)
                self.check_out(args[i + 1])
                seen = True
                i += 2
                continue
            if a.startswith("--output=") or a.startswith("--out="):
                self.check_out(a.split("=", 1)[1])
                seen = True
            i += 1
        if need_out and not seen:
            raise Deny("請加 -o out/vibe/%s/<檔名>.png：輸出檔要放在這個小專案自己的 out 資料夾" % self.app)

    # ------------------------------------------------------------------ 總入口

    def decide(self, tool, inp):
        """允許就回傳；不合規矩就丟 Deny。"""
        inp = inp if isinstance(inp, dict) else {}
        if tool in WRITE_TOOLS:
            self.check_write(inp.get("file_path") or inp.get("notebook_path") or inp.get("path"))
        elif tool == "Read":
            self.check_read(inp.get("file_path"))
        elif tool in ("Glob", "Grep", "LS"):
            self.check_read(inp.get("path") or self.root)
            for key in ("pattern", "glob"):
                pat = inp.get(key)
                if tool == "Glob" and key == "pattern" or key == "glob":
                    if isinstance(pat, str) and (os.path.isabs(pat) or ".." in pat.split("/")):
                        raise Deny("%s 不能是絕對路徑或含 .." % key)
        elif tool == "Bash":
            self.check_bash(inp.get("command"))
        elif tool == "WebSearch" and self.network:
            if not isinstance(inp.get("query"), str) or not inp["query"].strip():
                raise Deny("搜尋要有關鍵字")
        elif tool == "WebFetch" and self.network:
            self._check_url(inp.get("url"))
        else:
            raise Deny("這個工具（%s）在 vibe 模式不能用" % tool)


def hook_main(stdin=None, env=None, out=None, argv=None):
    """Claude Code PreToolUse hook：stdin 是事件 JSON，stdout 回決定。出任何錯都拒絕。"""
    env = env if env is not None else os.environ
    out = out or sys.stdout
    network = "--network" in (sys.argv[1:] if argv is None else argv)
    try:
        ev = json.loads((stdin or sys.stdin).read())
        g = Guard(env.get("EW_VIBE_ROOT") or ev.get("cwd") or os.getcwd(), env.get("EW_VIBE_APP", ""), network=network,
                  code_root=env.get("EW_VIBE_CODE_ROOT"), commands=json.loads(env.get("EW_VIBE_COMMANDS") or "{}"),
                  readable=json.loads(env.get("EW_VIBE_READ") or "[]"))
        g.decide(ev.get("tool_name"), ev.get("tool_input"))
        decision, why = "allow", "vibe guard：符合規矩"
    except Deny as e:
        decision, why = "deny", "vibe 權限：" + str(e)
    except Exception as e:  # noqa: BLE001  fail-closed
        decision, why = "deny", "vibe 權限檢查出錯，一律拒絕：%s: %s" % (type(e).__name__, e)
    out.write(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                                  "permissionDecisionReason": why}}, ensure_ascii=False))
    out.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(hook_main())
