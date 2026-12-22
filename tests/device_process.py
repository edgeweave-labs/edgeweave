"""A device of a board file in a process of its own, for tests of commands that are separate processes: python3 -m tests.device_process HUB_FILE BOARD NAME."""
import argparse
import sys

from cli.tool import run_node
from tests.fake_device.node import FakeDevice

if __name__ == "__main__":
    hub_file, board, name = sys.argv[1:]
    sys.exit(run_node(argparse.Namespace(hub_file=hub_file, board=board, name=name, fixture=[], sandbox=True, json=False), FakeDevice))
