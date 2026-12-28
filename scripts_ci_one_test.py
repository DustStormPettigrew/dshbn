"""Throwaway: run the GUI test that stalls on Windows, printing any message box instead of waiting on it."""
import faulthandler
import logging
import sys
import unittest

faulthandler.dump_traceback_later(300, exit=True)
from PySide6.QtWidgets import QMessageBox  # noqa: E402


def show(*args, **kwargs):
    print("MESSAGE BOX:", [str(a) for a in args[1:3]], flush=True)
    return QMessageBox.Ok


QMessageBox.warning = staticmethod(show)
QMessageBox.critical = staticmethod(show)
QMessageBox.information = staticmethod(show)
import tests  # noqa: E402,F401  (its setup first)
logging.getLogger("discrip").addHandler(logging.StreamHandler(sys.stdout))
logging.getLogger("discrip").setLevel(logging.INFO)
unittest.main(module=None, argv=["unittest", "-v", "tests.test_gui.GuiTests.test_extra_language_button_is_one_time"])
