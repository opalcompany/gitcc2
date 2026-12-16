"""The main window's methods by area (refactoring R4, owner 2026-12-14).

Each module holds one mixin class; gitcc.window.MainWindow inherits from all of them.
The mixins have no __init__ and no state of their own: every attribute is created in
MainWindow (window.py), and tests/test_window_split.py checks that each one used here
exists there and that no method is defined twice. Each mixin's docstring names the
window's attributes it uses.
"""
