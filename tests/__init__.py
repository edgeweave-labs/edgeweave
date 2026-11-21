"""…"""
import os

# 同理：host.actions 的設定檔（~/.config/edgeweave/host-actions.toml）也不讀主機真正的；測試要動作目錄就明確傳 Catalog
os.environ.setdefault("EDGEWEAVE_HOST_ACTIONS_CONFIG", "/nonexistent/edgeweave-test-host-actions.toml")
