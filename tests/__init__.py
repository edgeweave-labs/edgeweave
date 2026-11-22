"""…"""
import os

# 同理：host.actions 的設定檔（~/.config/edgeweave/host-actions.toml）也不讀主機真正的；測試要動作目錄就明確傳 Catalog
os.environ.setdefault("EDGEWEAVE_HOST_ACTIONS_CONFIG", "/nonexistent/edgeweave-test-host-actions.toml")
# 同理：ha.entity 的設定與憑證（~/.config/edgeweave/ha.toml、~/.config/edgeweave/edgeweave-ha.env）也不讀主機真正的；測試要 HA 就明確傳接到假 HA 的 HaSource
os.environ.setdefault("EDGEWEAVE_HA_CONFIG", "/nonexistent/edgeweave-test-ha.toml")
os.environ.setdefault("EDGEWEAVE_HA_ENV", "/nonexistent/edgeweave-test-ha.env")
