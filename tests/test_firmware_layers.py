"""韌體分層（docs/design/firmware-layers.md）的原始碼守衛。韌體在主機上跑不了，分層規則用原始碼釘住：

  Molt（deps/molt）      OTA 與遠端 log 的所有實作；不認識 edgeweave。
  兼容層（ew_compat）    只把 node_core 的 platform hook 接到 Molt API；不寫邏輯、不碰 esp_ota_*。
  板子層                 腳位、分區、驅動；不碰 OTA、不碰 Molt。
  node_core              可攜核心；不認識 Molt。
依賴只能由上往下。也釘住 OTA 的安全性質（factory 永不寫、mark_valid 的時機、分區表）。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IDF = ROOT / "firmware" / "idf"
COMPAT = IDF / "common" / "ew_compat"
MOLT = ROOT / "deps" / "molt"
BOARDS = ("epd154g", "lcd349", "e1002", "metalio")


def strip_comments(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return "\n".join(l.split("//")[0] for l in text.splitlines())


def code(path):
    return strip_comments(Path(path).read_text(encoding="utf-8"))


def sources(root, exts=(".c", ".cc", ".cpp", ".h", ".hpp")):
    return [p for p in sorted(Path(root).rglob("*")) if p.is_file() and p.suffix in exts]


def board_layer_files():
    """板子層：每塊板子的 main 與它自己的元件（board、ble…）；edgeweave_node 只是把 node_core 編進來的包裝。"""
    out = []
    for b in BOARDS:
        out += sources(IDF / b)
    return out


def cmake_files():
    out = []
    for b in BOARDS:
        out += [p for p in sorted((IDF / b).rglob("CMakeLists.txt"))]
    return out


class DesignDocument(unittest.TestCase):
    def test_the_design_document_has_the_firmware_layering_rules(self):
        sec = (ROOT / "docs" / "design" / "firmware-layers.md").read_text(encoding="utf-8")
        self.assertRegex(sec, r"(?m)^# Firmware layering")
        for needle in ("Molt", "BorrowLink", "Hub", "Glue layer", "Board layer", "node_core", "esp_ota_", "Dependencies only point downward",
                       "golden-vector", "Responsible for", "Must not", "How to change it", "Where does a new feature go", "remote log",
                       "submodule pointer", "PROTOCOL.md"):
            self.assertIn(needle, sec, needle)
        self.assertIn("+-", sec)              # the dependency diagram

    def test_the_other_docs_point_at_that_section(self):
        for rel in (".agents/skills/weave-device/SKILL.md", "AGENTS.md"):        # firmware/README.md joins when the firmware folder is documented in English
            self.assertIn("docs/design/firmware-layers.md", (ROOT / rel).read_text(encoding="utf-8"), rel)
            self.assertIn("firmware layering", (ROOT / rel).read_text(encoding="utf-8"), rel)


class BoardLayerStaysOutOfOta(unittest.TestCase):
    FORBIDDEN = [r"\besp_ota_\w*", r"\bota::", r"\bremote_log::", r"molt/", r"\besp_app_format\b", r"esp_https_ota", r"\bboot_factory\b",
                 r"\besp_log_set_vprintf\b", r"\bplat(?:form)?\.(?:ota_\w+|restart|log_tail)\b", r"\bplat->(?:ota_\w+|restart|log_tail)\b"]

    def test_no_board_source_touches_ota_molt_or_the_log_hook(self):
        bad = []
        for p in board_layer_files():
            c = code(p)
            for pat in self.FORBIDDEN:
                for m in re.finditer(pat, c):
                    bad.append("%s: %s" % (p.relative_to(ROOT), m.group(0)))
        self.assertEqual(bad, [], "板子層不准碰 OTA／Molt／log 掛勾（那是膠合層 ew_compat 的事，見 docs/design/firmware-layers.md）")

    def test_board_build_files_do_not_depend_on_molt_or_app_update(self):
        bad = []
        for p in cmake_files():
            for line in strip_comments(p.read_text(encoding="utf-8")).replace("#", "//").splitlines():
                if re.search(r"\b(app_update|molt)\b", line) and "EXTRA_COMPONENT_DIRS" not in line:
                    bad.append("%s: %s" % (p.relative_to(ROOT), line.strip()))
        self.assertEqual(bad, [])

    def test_every_board_gets_ota_and_log_only_through_the_compat_layer(self):
        for b in BOARDS:
            c = code(IDF / b / "main" / "app_main.cpp")
            self.assertIn("ew_compat_init(", c, b)
            self.assertIn("ew_compat_attach(&plat)", c, b)
            self.assertIn("ew_compat", (IDF / b / "main" / "CMakeLists.txt").read_text(), b)
            self.assertIn("firmware/idf/common", (IDF / b / "CMakeLists.txt").read_text(), b)

    def test_compat_init_runs_before_anything_else_is_logged(self):
        for b in BOARDS:
            c = code(IDF / b / "main" / "app_main.cpp")
            body = c[c.index("void app_main(void)"):]
            self.assertLess(body.index("ew_compat_init("), body.index("ESP_LOG"), b)
            first_stmt = body[body.index("{") + 1:].strip().splitlines()[0]
            self.assertIn("ew_compat_init(", first_stmt, b)


class BacklightPwmStaysInTheBoardLayer(unittest.TestCase):
    """GPIO42（3.49 的背光 PWM 腳）與 LEDC 只在 lcd_board 元件碰；lcd349 的 app_main、node_core、兼容層、host 都不准。
    node_core 只認 platform hook（backlight_set／backlight_get）。"""

    OWNER = IDF / "lcd349" / "components" / "lcd_board"

    def test_ledc_and_gpio42_are_touched_only_inside_lcd_board(self):
        bad = []
        # epd154g 是另一塊板子，GPIO42 在它上面是別的東西（它自己的板子層）；這裡守的是 3.49 的腳。
        pool = sources(IDF / "lcd349") + sources(COMPAT) + sources(ROOT / "firmware" / "node_core") + sources(ROOT / "firmware" / "host")
        for p in pool:
            if self.OWNER in p.parents:
                continue
            c = code(p)
            for pat in (r"\bledc_\w+", r"\bdriver/ledc\.h", r"\bGPIO_NUM_42\b", r"\bkBacklightPinGpio\b"):
                for m in re.finditer(pat, c):
                    bad.append("%s: %s" % (p.relative_to(ROOT), m.group(0)))
        self.assertEqual(bad, [], "LEDC／GPIO42 只准在 firmware/idf/lcd349/components/lcd_board（板子層）")

    def test_node_core_only_knows_the_hooks(self):
        h = code(ROOT / "firmware" / "node_core" / "node_core.h")
        self.assertRegex(h, r"int \(\*backlight_set\)\(void \*ctx, int level\);")
        self.assertRegex(h, r"int \(\*backlight_get\)\(void \*ctx\);")
        self.assertRegex(h, r"int \(\*screen_off\)\(void \*ctx\);")                       # 螢幕亮滅也只是 hook（板子層做，見 board_display）
        self.assertRegex(h, r"int \(\*screen_idle\)\(void \*ctx, int seconds\);")
        self.assertRegex(h, r"int \(\*screen_poll\)\(void \*ctx, int \*on, int \*why\);")
        self.assertRegex(h, r"int \(\*screen_wake\)\(void \*ctx\);")


class CompatLayerIsThinGlue(unittest.TestCase):
    def test_compat_layer_only_calls_molts_public_api(self):
        c = code(COMPAT / "ew_compat.cpp")
        for pat in (r"\besp_ota_\w*", r"\bota::Session\b", r"\besp_partition_\w*", r"\besp_log_set_vprintf\b", r"\besp_flash\w*",
                    r"\bnvs_\w+", r"\bheap_caps\w*"):
            self.assertIsNone(re.search(pat, c), pat)
        self.assertRegex(c, r"#include \"molt/ota_push\.hpp\"")
        self.assertRegex(c, r"#include \"molt/remote_log\.hpp\"")
        cm = (COMPAT / "CMakeLists.txt").read_text()
        self.assertNotIn("app_update", cm)
        self.assertIn("REQUIRES edgeweave_node molt", cm)

    def test_compat_layer_has_no_control_flow_beyond_the_hook_mapping(self):
        # 「不寫邏輯」的粗略量法：沒有迴圈、switch、try；if 只出現在 hook 的 0／-1 轉換（三元式）以外就不允許。
        c = code(COMPAT / "ew_compat.cpp")
        for pat in (r"\bfor\s*\(", r"\bwhile\s*\(", r"\bswitch\s*\(", r"\btry\b", r"\bif\s*\("):
            self.assertIsNone(re.search(pat, c), pat)
        self.assertLess(len(c.splitlines()), 90)   # 每多一個 hook 對應多幾行（ota_boot_factory：2026-11-24 加）；真正的守衛是上面「沒有控制流程」

    def test_ota_hooks_map_one_to_one_onto_pushupdate(self):
        c = code(COMPAT / "ew_compat.cpp")
        for hook, call in (("ota_begin", "g_push.begin("), ("ota_write", "g_push.write("), ("ota_finish", "g_push.finish("),
                           ("ota_abort", "g_push.abort("), ("ota_mark_valid", "ota::PushUpdate::confirm()"),
                           ("ota_info", "ota::PushUpdate::status()")):
            self.assertIn("plat->%s = %s;" % (hook, hook), c)
            self.assertIn(call, c, hook)
        self.assertIn("plat->log_tail = log_tail;", c)
        self.assertIn("remote_log::read(", c)

    def test_mark_valid_is_confirmed_in_exactly_one_place_and_only_via_molt(self):
        hits = []
        for p in sources(ROOT / "firmware") + sources(IDF):
            if re.search(r"ota::PushUpdate::confirm\(\)|esp_ota_mark_app_valid|ota::mark_valid", code(p)):
                hits.append(str(p.relative_to(ROOT)))
        self.assertEqual(sorted(set(hits)), ["firmware/idf/common/ew_compat/ew_compat.cpp"])


class FactoryRescue(unittest.TestCase):
    """sys.firmware.rescue（M7 演練情境 4）：切 factory 是 Molt 的事（ota::boot_factory），兼容層一行對應，node_core 只經 hook、而且在回覆送出之後才呼叫。"""

    def test_ota_boot_factory_hook_is_one_line_in_the_compat_layer(self):
        c = code(COMPAT / "ew_compat.cpp")
        self.assertIn("plat->ota_boot_factory = ota_boot_factory;", c)
        self.assertEqual(c.count("ota::boot_factory()"), 1)
        fn = [l for l in c.splitlines() if l.startswith("int ota_boot_factory(")]
        self.assertEqual(len(fn), 1)
        self.assertIn("ota::boot_factory() == ESP_OK ? 0 : -1", fn[0])           # 一行：沒有判斷、重試、狀態
        self.assertRegex(c, r"#include \"molt/ota\.hpp\"")

    def test_no_board_source_names_boot_factory(self):
        for p in board_layer_files():
            self.assertNotRegex(code(p), r"\bboot_factory\b", p.name)

    def test_node_core_switches_only_after_the_reply_and_only_through_the_hook(self):
        c = code(ROOT / "firmware" / "node_core" / "node_core.c")
        rpc = c[c.index("static int rpc_fw_rescue("):]
        rpc = rpc[:rpc.index("\n}\n")]
        self.assertNotIn("ota_boot_factory(", rpc)                                # RPC 處理裡只設旗子、回覆
        self.assertIn("reply_ota(n, q->id, 1, NULL, 0)", rpc)
        # 呼叫點只有兩處：一輪結束時（遠端的 rescue）與 node_request_rescue（本機的救援組合鍵，T7）；後者就是整個函式的目的
        self.assertEqual(len(re.findall(r"plat\.ota_boot_factory\(", c)), 2)
        local = c[c.index("int node_request_rescue("):]
        local = local[:local.index("\n}\n")]
        self.assertEqual(len(re.findall(r"plat\.ota_boot_factory\(", local)), 1)
        self.assertLess(local.index("plat.ota_boot_factory("), local.index("plat.restart("))
        cyc = c[c.index("if (n->ota_restart) {\n        int go = 1;"):]
        self.assertLess(cyc.index("close_session(n)"), cyc.index("plat.ota_boot_factory("))
        self.assertLess(cyc.index("plat.ota_boot_factory("), cyc.index("plat.restart("))   # 順序：回覆（早就送了）→ 切 factory → 重開機

    def test_molts_boot_factory_only_points_the_bootloader_and_never_writes_factory(self):
        c = code(MOLT / "src" / "ota.cpp")
        fn = c[c.index("esp_err_t boot_factory()"):]
        fn = fn[:fn.index("\n}\n")]
        self.assertIn("esp_ota_set_boot_partition(factory)", fn)
        self.assertNotRegex(fn, r"esp_partition_write|esp_partition_erase|esp_ota_begin|esp_restart")   # 只切不寫、不重開機（呼叫者決定）

    def test_the_contract_declares_rescue_as_a_new_method_of_sys_firmware(self):
        import contract
        c = contract.load()
        self.assertIn("rescue", c["capabilities"]["sys.firmware"]["methods"])
        self.assertIn('"rescue"', (ROOT / "firmware" / "tools" / "gen_board.py").read_text())


class BootDiagnostics(unittest.TestCase):
    """開機原因與跨重開機的 log（2026-11-20 觸控條斷電後沉默 21.5 小時卻查不出原因）：值的來源在 Molt，兼容層只轉接。"""

    def test_molts_reset_names_are_exactly_the_contracts_enum(self):
        import contract
        names = re.findall(r'return "([a-z_]+)";', code(MOLT / "src" / "reset_reason.cpp"))
        self.assertEqual(sorted(names), sorted(contract.load()["enums"]["ResetReason"]))

    def test_boot_info_hook_maps_onto_molt_and_node_core_only_calls_the_hook(self):
        c = code(COMPAT / "ew_compat.cpp")
        self.assertIn("plat->boot_info = boot_info;", c)
        self.assertIn("reset_reason::name()", c)
        self.assertIn("remote_log::boot_count()", c)
        core = code(ROOT / "firmware" / "node_core" / "node_core.c")
        self.assertIn("n->plat.boot_info(", core)

    def test_the_log_ring_lives_in_rtc_noinit_memory_and_is_installed_first(self):
        c = code(COMPAT / "ew_compat.cpp")
        self.assertRegex(c, r"RTC_NOINIT_ATTR remote_log::PersistentStore<kEwLogRingBytes> g_log_store;")
        init = c[c.index("void ew_compat_init()"):]
        self.assertLess(init.index("remote_log::install_persistent(g_log_store)"), init.index("report_boot"))
        self.assertNotIn("remote_log::install(", c)             # 不再有只在 RAM 的那一份
        size = int(re.search(r"kEwLogRingBytes = (\d+);", code(COMPAT / "include" / "ew_compat.h")).group(1))
        self.assertLessEqual(size, 4096)                       # RTC 慢速記憶體共 8 KB，還要留給 UsbNote 等


class NodeCoreDoesNotKnowMolt(unittest.TestCase):
    def test_node_core_has_no_molt_includes_or_identifiers(self):
        for p in sources(ROOT / "firmware" / "node_core"):
            c = code(p)
            self.assertIsNone(re.search(r"molt|\bota::|\bremote_log::|\besp_", c, re.I), p.name)

    def test_node_core_reaches_the_log_only_through_the_platform_hook(self):
        c = code(ROOT / "firmware" / "node_core" / "node_core.c")
        self.assertIn("n->plat.log_tail(", c)
        self.assertEqual(sorted(p.name for p in (ROOT / "firmware" / "node_core").glob("*log*")), [])    # 環形緩衝不在 node_core


class NodeCoreLocalEntryStaysPortable(unittest.TestCase):
    """node_core 的本機入口（node_local_call 等，T2）只認 platform hook；不認識系統層、字型、Lua runtime，也沒有 RTOS 或 ESP-IDF 的鎖。"""

    def test_node_core_does_not_know_the_system_layer_or_the_rtos(self):
        for p in sources(ROOT / "firmware" / "node_core"):
            c = code(p)
            self.assertIsNone(re.search(r"ew_system|ew_font|ew_runtime|\blua_|\brt_[a-z]|freertos|xSemaphore|pthread", c, re.I), p.name)

    def test_the_lock_is_a_platform_hook_and_is_never_recursive_in_node_core(self):
        c = code(ROOT / "firmware" / "node_core" / "node_core.c")
        self.assertIn("n->plat.lock(n->plat.ctx)", c)
        self.assertIn("n->plat.unlock(n->plat.ctx)", c)
        self.assertEqual(c.count("n->plat.net_recv("), 1)                      # 收訊只有 pump 一處，而 pump 的呼叫端都不持鎖（tests/test_node_local.py 在執行期驗）


BORROWLINK = ROOT / "deps" / "borrowlink"
# 外部函式庫不准認識 edgeweave：專案名、node_core、weave、Hub、Molt（BorrowLink 也不認識 Molt）、能力名稱、OTA／log 語意。
LIB_FORBIDDEN = r"edgeweave|node_core|\bweave|\bhub\b|sys\.(?:log|firmware)|display\.scene|node\.sleep|input\.(?:button|touch)|sense\.|\bcapabilit"


class BorrowLinkStaysGeneric(unittest.TestCase):
    """BorrowLink 只做傳輸與編解碼。守衛只掃函式庫本體（include/、src/、profiles/、adapters/）；
    docs/、examples/、tests/interop 本來就提到 EdgeWeave（示範與互通測試），是已知的歷史例外。"""

    def test_library_sources_do_not_know_edgeweave_molt_or_ota_and_log_semantics(self):
        bad = []
        for d in ("include", "src", "profiles", "adapters"):
            for p in sources(BORROWLINK / d):
                for m in re.finditer(LIB_FORBIDDEN + r"|\bmolt\b|\bota\b|\bfirmware\b|manifest", strip_comments(p.read_text(encoding="utf-8")), re.I):
                    bad.append("%s: %s" % (p.relative_to(BORROWLINK), m.group(0)))
        self.assertEqual(bad, [], "BorrowLink 函式庫本體不准認識 edgeweave／Molt／OTA／log 語意（見 docs/design/firmware-layers.md）")

    def test_comments_in_library_sources_do_not_name_the_consumers_either(self):
        bad = []
        for d in ("include", "src", "profiles", "adapters"):
            for p in sources(BORROWLINK / d):
                for m in re.finditer(r"edgeweave|node_core|\bmolt\b|\bhub\b", p.read_text(encoding="utf-8"), re.I):
                    bad.append("%s: %s" % (p.relative_to(BORROWLINK), m.group(0)))
        self.assertEqual(bad, [])

    def test_the_wire_format_has_one_home_upstream(self):
        # edgeweave 裡不另外定義線格式：link/wire.py 只該引用 PROTOCOL.md 的 golden vector 來驗，這裡確認文件還在、
        # 而且 edgeweave 沒有複製一份 PROTOCOL.md。
        self.assertTrue((BORROWLINK / "docs" / "PROTOCOL.md").exists())
        self.assertEqual([p for p in ROOT.rglob("PROTOCOL.md") if "deps" not in p.parts and "build" not in p.parts], [])


class MoltStaysGeneric(unittest.TestCase):
    def test_molt_does_not_know_edgeweave(self):
        bad = []
        for p in sources(MOLT / "include") + sources(MOLT / "src") + sources(MOLT / "tests") + sources(MOLT / "examples", (".cpp", ".hpp", ".h", ".c")):
            if "managed_components" in p.parts or "build" in p.parts:
                continue
            c = code(p)
            for m in re.finditer(LIB_FORBIDDEN + r"|borrowlink|weave_|#include\s+[\"<](?:node|weave|bl_)", c, re.I):
                bad.append("%s: %s" % (p.relative_to(MOLT), m.group(0)))
        self.assertEqual(bad, [], "Molt 是通用的裝置函式庫：不准出現 edgeweave 的東西")

    def test_molt_headers_for_the_new_features_use_no_edgeweave_types(self):
        for rel in ("include/molt/logring.h", "include/molt/remote_log.hpp", "include/molt/ota_push.hpp",
                    "include/molt/ota_push_decision.hpp"):
            t = (MOLT / rel).read_text(encoding="utf-8")
            self.assertNotRegex(t, r"#include\s+\"(?!molt/)[a-z_]+\.h", rel)


class OtaSafety(unittest.TestCase):
    def test_partition_tables_keep_factory_and_two_equal_ota_slots(self):
        for b in BOARDS:
            rows = {}
            for l in (IDF / b / "partitions.csv").read_text().splitlines():
                if l.strip() and not l.startswith("#"):
                    f = [x.strip() for x in l.rstrip(",").split(",")]
                    rows[f[0]] = f
            self.assertEqual(rows["factory"][2], "factory", b)
            self.assertEqual(rows["factory"][3], "0x20000", b)             # 有線燒錄放這裡；ROM 在 otadata 壞掉時開它
            self.assertEqual(rows["ota_0"][5 - 1], rows["ota_1"][5 - 1], b)  # 兩個槽一樣大
            self.assertGreaterEqual(int(rows["ota_0"][4], 0), 0x200000, b)         # 至少 2MB（e1002 的 32MB flash 用 3MB）
            self.assertIn("otadata", rows, b)

    def test_rollback_is_enabled_in_both_boards(self):
        for b in BOARDS:
            self.assertIn("CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE=y", (IDF / b / "sdkconfig.defaults").read_text(), b)

    def test_molt_session_never_writes_factory_and_picks_its_slot_from_the_ota_list(self):
        for rel in ("src/ota_session.cpp", "src/ota_push.cpp"):
            c = code(MOLT / rel)
            self.assertNotRegex(c, r"APP_FACTORY|\"factory\"|esp_partition_write|esp_partition_erase", rel)
        c = code(MOLT / "src/ota_session.cpp")
        self.assertIn("esp_ota_get_next_update_partition(nullptr)", c)       # 永遠是「目前不跑的 OTA 槽」
        self.assertLess(c.index("image_verdict_message"), c.index("open_slot()") if "return opened" not in c else c.index("const esp_err_t opened"))

    def test_molt_judges_the_header_before_it_erases_the_slot(self):
        c = code(MOLT / "src/ota_session.cpp")
        w = c[c.index("esp_err_t Session::write("):]
        self.assertLess(w.index("prefix_.feed("), w.index("open_slot()"))
        self.assertLess(w.index("ImageVerdict::Ok"), w.index("open_slot()"))

    def test_confirm_marks_valid_only_while_pending(self):
        c = code(MOLT / "src/ota_push.cpp")
        self.assertRegex(c, r"if \(pending_verify\(readable\)\) \(void\)mark_valid\(\);")

    def test_node_core_confirms_only_after_the_hub_accepted_the_manifest(self):
        c = code(ROOT / "firmware" / "node_core" / "node_core.c")
        cyc = c[c.index("static int node_cycle_once"):]
        i_ok = cyc.index("publish_finish(n, 5000)")           # manifest 在鎖內送出（publish_begin）、鎖外等 ACK（publish_finish）：被接受才往下走
        self.assertLess(cyc.index("publish_begin(n, WEAVE_TOPIC_MANIFEST"), i_ok)
        i_fail = cyc.index("manifest was not accepted")
        i_valid = cyc.index("n->plat.ota_mark_valid(")
        self.assertLess(i_ok, i_valid)
        self.assertLess(i_fail, i_valid)                     # 宣告被拒絕的路徑（goto sleep_now）在 mark_valid 之前就離開了
        self.assertEqual(len(re.findall(r"ota_mark_valid\(", c)), 1)
        between = cyc[i_fail:i_valid]
        self.assertIn("goto sleep_now", between)              # 沒被接受就睡回去，下次重開機 bootloader 回滾
        self.assertIn("n->result.connected = 1;", between)

    def test_lcd349_announces_its_firmware_version(self):
        # sys.firmware.status 回報的版本來自 cfg.fw_version；沒設就是 "unknown"，Hub 永遠不會推更新。
        c = code(IDF / "lcd349" / "main" / "app_main.cpp")
        self.assertIn("cfg.fw_version = EW_FW_VERSION;", c)

    def test_hub_only_pushes_matching_boards(self):
        c = code(ROOT / "hub" / "firmware.py")
        self.assertIn("read_latest(self.dir, rec.board)", c)
        self.assertIn('d.get("board") == board', c)


if __name__ == "__main__":
    unittest.main()


class RuntimeSplit(unittest.TestCase):
    """weave_rt 拆成可攜核心＋平台（SPEC-METALIO §4、wave2 T1）。"""

    def test_runtime_core_has_no_platform_code(self):
        c = code(ROOT / "runtime" / "rt_core.c") + code(ROOT / "runtime" / "rt_core.h")
        for pat in (r"#\s*include\s*<(?:stdio|poll|unistd|time)\.h>", r"#\s*include\s*<sys/", r"\besp_\w+", r"\bfreertos\b",
                    r"\bFreeRTOS\b", r"\brealpath\b", r"\bfopen\b", r"\bheap_caps_\w+", r"\bmolt\b"):
            self.assertIsNone(re.search(pat, c), "runtime/rt_core.{c,h} 不能出現 %s" % pat)

    def test_board_layer_does_not_know_lua(self):
        bad = []
        for b in BOARDS:
            for p in sources(IDF / b / "components"):
                for m in re.finditer(r"\b(?:lua_\w+|luaL_\w+|rt_\w+|ew_runtime\w*)\b", code(p)):
                    bad.append("%s: %s" % (p.relative_to(ROOT), m.group(0)))
        self.assertEqual(bad, [], "板子層不認識 Lua 與 runtime")

    def test_node_core_does_not_know_lua(self):
        for p in sources(ROOT / "firmware" / "node_core"):
            self.assertIsNone(re.search(r"\b(?:lua_\w+|luaL_\w+|rt_new|rt_deliver|ew_runtime\w*)\b", code(p)), p.name)


SYS = ROOT / "firmware" / "ew_system"
METALIO_MAIN = IDF / "metalio" / "main"


class SystemLayer(unittest.TestCase):
    """系統層（firmware/ew_system，wave2 T7）：可攜、只在主映像、板子層與 node_core 都不認識它的內部。"""

    def test_system_layer_is_portable(self):
        bad = []
        for p in sources(SYS):
            for m in re.finditer(r"\besp_\w+|\bfreertos\b|\bFreeRTOS\b|\bmolt\b|\bota::|\bheap_caps_\w+|#\s*include\s*<(?:pthread|unistd|poll)\.h>", code(p)):
                bad.append("%s: %s" % (p.name, m.group(0)))
        self.assertEqual(bad, [], "firmware/ew_system 不能出現 ESP-IDF、FreeRTOS、Molt 與 OS 標頭")

    def test_system_layer_does_not_use_the_stdlib_allocator(self):
        for p in sources(SYS, exts=(".c",)):
            self.assertIsNone(re.search(r"\b(?:malloc|calloc|realloc|free)\s*\(", code(p)), "%s：配置一律經 plat.alloc（裝置上是 PSRAM）" % p.name)

    def test_board_layer_does_not_reach_into_the_system_layer(self):
        bad = []
        for b in BOARDS:
            for p in sources(IDF / b / "components"):
                for m in re.finditer(r"#\s*include\s*[\"<](ew_sys\w*|ew_apps|apphost|fgapp|keyroute|ew_system\w*)\.h", code(p)):
                    if m.group(1) != "ew_system":
                        bad.append("%s: %s" % (p.name, m.group(0)))
                if re.search(r"\bew_(?:system|keyroute|keymap|apps)\w*", code(p)):
                    bad.append("%s 用了系統層的名字" % p.name)
        self.assertEqual(bad, [])

    def test_node_core_does_not_know_the_system_layer_internals(self):
        for p in sources(ROOT / "firmware" / "node_core"):
            self.assertIsNone(re.search(r"\bew_(?:system|keyroute|keymap|apps|sys_)\w*|\bsysapps\b", code(p)), p.name)

    def test_system_layer_reaches_the_node_only_through_the_public_local_entry(self):
        for p in sources(SYS, exts=(".c",)):
            c = code(p)
            self.assertIsNone(re.search(r"->\s*(?:cur_payload|els|pool|out|tx|rx|wire|fb)\b", c.replace("s->outbuf", "").replace("s->argbuf", "")), p.name)
            self.assertIsNone(re.search(r"\bnode_(?:run_cycle|init)\b", c), "%s：系統層不開節點的週期" % p.name)

    def test_weave_lua_is_embedded_by_path_only(self):
        cm = (IDF / "common" / "ew_runtime" / "CMakeLists.txt").read_text(encoding="utf-8")
        self.assertIn("EW_RT_EMBED_C", cm)                       # 內建 Lua 位元碼的 C 檔由 Makefile 的 build/rt_embed.c 產生，這個元件只收下
        self.assertIn("RT_LUA = $(sort $(wildcard runtime/lua/*.lua))", (ROOT / "Makefile").read_text(encoding="utf-8"))
        found = [p for p in ROOT.rglob("weave.lua") if not any(x in p.parts for x in ("build", "deps", ".git", "out"))]
        self.assertEqual([p.relative_to(ROOT).as_posix() for p in found], ["runtime/lua/weave.lua"])
        sysapp_cm = (IDF / "common" / "ew_system_idf" / "CMakeLists.txt").read_text(encoding="utf-8")
        self.assertNotIn("weave.lua", sysapp_cm)

    def test_system_layer_and_system_apps_are_in_the_main_image_only(self):
        cm = (METALIO_MAIN / "CMakeLists.txt").read_text(encoding="utf-8")
        rescue_branch, main_branch = cm.split("if(CONFIG_EW_RESCUE_IMAGE)")[1].split("else()", 1)
        self.assertNotIn("system_main", rescue_branch)
        self.assertIn('"system_main.cpp"', main_branch)
        app = (METALIO_MAIN / "app_main.cpp").read_text(encoding="utf-8")
        self.assertRegex(app, r"#if !CONFIG_EW_RESCUE_IMAGE\s*\n#include \"system_main\.h\"")
        for call in ("system_start(", "system_attach(", "system_hub_changed("):
            for m in re.finditer(re.escape(call), app):
                head = app[:m.start()]
                self.assertGreater(head.rfind("#if !CONFIG_EW_RESCUE_IMAGE"), head.rfind("#endif"), "%s 不在 #if !CONFIG_EW_RESCUE_IMAGE 裡" % call)
        for p in sources(METALIO_MAIN):
            if p.name.startswith("rescue_"):
                self.assertNotRegex(code(p), r"ew_system|system_main|sysapps", p.name)

    def test_system_apps_live_in_firmware_sysapps_only(self):
        for p in ROOT.rglob("app.toml"):
            rel = p.relative_to(ROOT)
            if rel.parts[0] in ("build", "deps", "out", ".git"):
                continue
            if "system" in p.read_text(encoding="utf-8") or rel.parts[:2] == ("firmware", "sysapps"):
                ok = rel.parts[:2] in (("firmware", "sysapps"), ("tests", "sysapps")) or (rel.parts[0] == "examples" and rel.parts[1].startswith("metalio-"))
                self.assertTrue(ok, str(rel))   # examples/metalio-*: device apps for the simulator, never in the firmware
        self.assertFalse((ROOT / "sysapps").exists())
        self.assertFalse((ROOT / "examples" / "sysapps").exists())

    def test_test_apps_reach_the_firmware_only_with_the_kconfig_switch(self):
        raw = (IDF / "common" / "ew_system_idf" / "CMakeLists.txt").read_text(encoding="utf-8")
        cm = "\n".join(l for l in raw.splitlines() if not l.lstrip().startswith("#"))
        i = cm.index("if(CONFIG_EW_SYS_TESTAPPS)")
        block = cm[i:cm.index("    endif()", i)]
        self.assertGreater(block.count("tests/sysapps"), 0)
        self.assertEqual(cm.count("tests/sysapps"), block.count("tests/sysapps"))   # 只有 Kconfig 開關裡那一段
        kc = (METALIO_MAIN / "Kconfig.projbuild").read_text(encoding="utf-8")
        self.assertRegex(kc, r"config EW_SYS_TESTAPPS\s+bool[^\n]*\n\s+default n")

    def test_the_left_key_is_not_declared_to_the_hub(self):
        import tomllib
        with open(ROOT / "boards" / "metalio-e-ink4.toml", "rb") as f:
            board = tomllib.load(f)
        labels = [c["spec"]["label"] for c in board["capability"] if c["kind"] == "input.button"]
        self.assertNotIn("HOME", labels)
        self.assertNotIn("POWER", labels)

    def test_the_default_instruction_limit_is_the_measured_five_million(self):
        self.assertIn("#define RT_DEFAULT_INSTR_LIMIT 5000000ull", (ROOT / "runtime" / "rt_core.h").read_text(encoding="utf-8"))
        self.assertIn("RT_DEFAULT_INSTR_LIMIT", (SYS / "ew_system.h").read_text(encoding="utf-8"))
