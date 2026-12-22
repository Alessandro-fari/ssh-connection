#!/usr/bin/env python3
"""
Tests for the host groups: row building / filtering of the host list, the
group-name match, the "Gruppi" tray submenu (with its nested bitmap plan),
"Apri tutti" (PROD confirmation, sequential opening) and the popup's group
filter.

No network and no terminal: the launcher is faked, preferences and ssh config
point at temporary / example files.

Run:  py tests/test_groups.py
"""

import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root / "src"))

from ssh_connection.config.app_settings import AppSettings
from ssh_connection.gui import search_dialog as sd
from ssh_connection.gui import tray_icon_manager as tim
from ssh_connection.gui.search_dialog import ALL_GROUPS, build_host_rows
from ssh_connection.ssh.connection_tracker import tracker
from ssh_connection.ssh.ssh_config_parser import SshConfigParser
from ssh_connection.ssh.ssh_launcher import SshLauncher

EXAMPLE_CONFIG = project_root / "example_config" / "config"
TMP = Path(tempfile.mkdtemp(prefix="sshcm-groups-"))

ENVS = [("TEST", ["login_test", "app-server-tf01", "web-server-te01"]),
        ("PROD", ["login_prod", "app-server-pf01", "web-server-pe01"])]
GROUPS = {"Settlement": ["app-server-tf01", "app-server-pf01", "gone-host"],
          "Web": ["web-server-te01", "web-server-pe01"]}

PASSED, FAILED = [], []


def check(name, condition, detail=""):
    if condition:
        PASSED.append(name)
        print(f"  OK  {name}")
    else:
        FAILED.append(name)
        print(f"FAIL  {name}  {detail}")


def hosts_of(rows):
    return [r["host"] for r in rows if r["type"] == "host"]


def test_rows():
    print("\n[1] build_host_rows with groups")
    base = build_host_rows(ENVS, [], [], "", "Tutti")
    same = build_host_rows(ENVS, [], [], "", "Tutti", None, "")
    check("without groups the rows are unchanged", base == same)
    check("rows without groups carry an empty group list",
          all(r["groups"] == [] for r in base if r["type"] == "host"))

    rows = build_host_rows(ENVS, [], [], "", "Tutti", GROUPS, "Settlement")
    check("group filter keeps only the group's hosts (both environments)",
          hosts_of(rows) == ["app-server-tf01", "app-server-pf01"], str(hosts_of(rows)))
    check("hosts missing from the config are ignored", "gone-host" not in hosts_of(rows))
    check("sections stay TEST / PROD",
          [r["label"] for r in rows if r["type"] == "sep"] == ["TEST", "PROD"])
    check("rows list the host's groups",
          [r["groups"] for r in rows if r["type"] == "host"] == [["Settlement"], ["Settlement"]])

    rows = build_host_rows(ENVS, [], [], "", "PROD", GROUPS, "Settlement")
    check("group and environment filters combine", hosts_of(rows) == ["app-server-pf01"])
    check("'Tutti i gruppi' does not narrow",
          hosts_of(build_host_rows(ENVS, [], [], "", "Tutti", GROUPS, ALL_GROUPS))
          == hosts_of(base))
    check("unknown group shows nothing",
          hosts_of(build_host_rows(ENVS, [], [], "", "Tutti", GROUPS, "Nope")) == [])

    rows = build_host_rows(ENVS, ["app-server-tf01"], ["web-server-te01"], "", "Tutti", GROUPS, "Web")
    check("favorites outside the group are not listed",
          [r["label"] for r in rows if r["type"] == "sep"] == ["Recenti", "TEST", "PROD"],
          str([r["label"] for r in rows if r["type"] == "sep"]))

    multi = {"A": ["app-server-tf01"], "B": ["app-server-tf01"]}
    rows = build_host_rows(ENVS, [], [], "tf01", "Tutti", multi)
    check("a host in several groups lists all of them",
          rows[1]["groups"] == ["A", "B"], str(rows))
    check("group_label: one / several / none",
          sd.group_label(["A"]) == "A" and sd.group_label(["A", "B", "C"]) == "A +2"
          and sd.group_label([]) == "")


def test_group_name_match():
    print("\n[2] Typed text also matches group names")
    rows = build_host_rows(ENVS, [], [], "settle", "Tutti", GROUPS)
    check("group name matches its hosts", hosts_of(rows) == ["app-server-tf01", "app-server-pf01"],
          str(hosts_of(rows)))
    check("no group match without groups",
          hosts_of(build_host_rows(ENVS, [], [], "settle", "Tutti")) == [])

    groups = {"web": ["login_test"]}                    # group name 'web'
    rows = build_host_rows(ENVS, [], [], "web", "TEST", groups)
    check("host-name match ranks above group-name match",
          hosts_of(rows) == ["web-server-te01", "login_test"], str(hosts_of(rows)))
    check("match rank: name before group",
          sd._match_rank("web-server-te01", "web", ["x"]) < sd._match_rank("login_test", "web", ["web"]))
    check("no match -> None", sd._match_rank("a", "zzz", ["b"]) is None)
    rows = build_host_rows(ENVS, ["login_test"], [], "web", "TEST", groups)
    check("favorites still sort first", hosts_of(rows)[0] == "login_test", str(hosts_of(rows)))


def test_helpers():
    print("\n[3] Tray helpers: entries, hosts to open, PROD confirmation")
    check("search_group is sanitized to a stripped string",
          AppSettings._sanitize("search_group", "  Web ") == "Web"
          and AppSettings._sanitize("search_group", None) == ""
          and AppSettings._sanitize("search_group", 5) == "")
    env_of = {"app-server-tf01": "test", "app-server-pf01": "prod", "web-server-te01": "test", "web-server-pe01": "prod"}
    entries = tim.group_entries(GROUPS, env_of)
    check("group_entries drops hosts no longer in the config",
          entries[0] == ("Settlement", ["app-server-tf01", "app-server-pf01"]), str(entries))
    check("group_entries drops empty groups and keeps order",
          [g for g, _ in tim.group_entries({"Vuoto": ["x"], **GROUPS}, env_of)]
          == ["Settlement", "Web"])
    check("hosts_to_open skips the connected ones",
          tim.hosts_to_open(["a", "b", "c"], {"b"}) == ["a", "c"])
    check("prod_hosts picks only PROD",
          tim.prod_hosts(["app-server-tf01", "app-server-pf01"], env_of) == ["app-server-pf01"])
    check("TEST-only group needs no confirmation",
          tim.prod_hosts(["app-server-tf01", "web-server-te01"], env_of) == [])
    msg = tim.confirm_prod_message("Settlement", ["app-server-pf01"])
    check("confirmation names the group and the PROD hosts",
          "Settlement" in msg and "app-server-pf01" in msg and "PRODUZIONE" in msg, msg)


def test_reconnect_menu():
    print("\n[4b] Tray menu: Riconnetti for dropped sessions")
    import psutil
    alive = {"a": True, "b": False, "login_test": False, "Z": False}
    check("dropped_hosts: only dead ssh, jump hosts excluded, sorted",
          tim.dropped_hosts(["b", "a", "login_test", "Z"], alive.get) == ["b", "Z"])
    check("dropped_hosts: nothing active, nothing dropped",
          tim.dropped_hosts([], alive.get) == [])

    mgr = tim.TrayIconManager()
    AppSettings.set_groups({})
    labels = lambda: [getattr(i, "text", None) for i in mgr._menu_items()]
    check("healthy: no Riconnetti entry",
          not any(str(t).startswith("Riconnetti") for t in labels()))

    # This process owns a "console" without any ssh child = a dropped session.
    tracker.register("app-server-tf01", psutil.Process().pid)
    tracker.register("login_test", psutil.Process().pid)
    try:
        items = list(mgr._menu_items())
        texts = [getattr(i, "text", None) for i in items]
        ri = next((i for i, t in enumerate(texts) if str(t).startswith("Riconnetti")), -1)
        check("dropped session: Riconnetti (1 cadute) next to Cerca file",
              ri == texts.index("Cerca file...") + 1 and texts[ri] == "Riconnetti (1 cadute)",
              str(texts))
        check("it lists the host, not the jump host",
              [mi.text for mi in items[ri].submenu.items] == ["app-server-tf01"])
        plan_idx = [idx for idx, key, _ in mgr._bitmap_plan
                    # Init and the last entries come after it
                    if not str(key).startswith("init_")
                    and key not in ("icon:settings", "icon:power")]
        check("bitmap plan indices stay before the new entry", max(plan_idx) < ri, str(plan_idx))
        check("the dropped hosts are part of the refresh state",
              frozenset({"app-server-tf01"}) in mgr._current_state())

        calls = []
        real = SshLauncher.reconnect
        SshLauncher.reconnect = staticmethod(
            lambda host, auto=False: calls.append((host, auto)) or True)
        try:
            mgr._monitor = None
            mgr.reconnect_host("app-server-tf01")
            time.sleep(0.3)
            check("without a monitor the launcher reconnects (manual, not auto)",
                  calls == [("app-server-tf01", False)], str(calls))

            class FakeMonitor:
                seen = []

                def reconnect(self, host):
                    self.seen.append(host)
                    return True
            mgr._monitor = FakeMonitor()
            mgr.reconnect_host("app-server-tf01")
            check("with the monitor it goes through SessionMonitor.reconnect",
                  FakeMonitor.seen == ["app-server-tf01"] and len(calls) == 1)
        finally:
            SshLauncher.reconnect = real
            mgr._monitor = None
    finally:
        tracker._connections.clear()


def test_menu():
    print("\n[4] Tray menu: Gruppi submenu and nested bitmap plan")
    mgr = tim.TrayIconManager()
    AppSettings.set_groups({})
    items = list(mgr._menu_items())
    check("no groups -> no Gruppi entry", all(getattr(i, "text", None) != "Gruppi" for i in items))

    AppSettings.set_groups(GROUPS)
    items = list(mgr._menu_items())
    labels = [getattr(i, "text", None) for i in items]
    check("Gruppi entry present, before TEST and PROD",
          "Gruppi" in labels and labels.index("Gruppi") < labels.index("TEST"), str(labels))
    gi = labels.index("Gruppi")
    groups_menu = items[gi]
    group_titles = [mi.text for mi in groups_menu.submenu.items]
    check("one submenu per group, missing hosts excluded",
          group_titles == ["Settlement", "Web"], str(group_titles))
    settlement = groups_menu.submenu.items[0].submenu.items
    texts = [getattr(mi, "text", None) for mi in settlement]
    check("'Apri tutti' on top, then the hosts",
          texts[0] == "Apri tutti" and texts[2:] == ["app-server-tf01", "app-server-pf01"], str(texts))

    plan = {idx: (key, children) for idx, key, children in mgr._bitmap_plan}
    key, children = plan[gi]
    check("nested plan: one (key, children) per group",
          key == "icon:folder" and len(children) == 2,
          str(children))
    check("hosts get the bitmap of their own environment",
          children[0][1] == ["icon:open", None, "test_idle", "prod_idle"], str(children[0]))
    # Indices of the later entries still match their position
    test_idx = labels.index("TEST")
    check("TEST plan index still points at the TEST item",
          items[test_idx].text == "TEST" and test_idx in plan)

    import psutil
    tracker.register("app-server-pf01", psutil.Process().pid)
    try:
        items = list(mgr._menu_items())
        gi = [getattr(i, "text", None) for i in items].index("Gruppi")
        titles = [mi.text for mi in items[gi].submenu.items]
        plan = {idx: (key, children) for idx, key, children in mgr._bitmap_plan}
        check("active host: green bitmap and count in the title",
              titles[0] == "Settlement (1 attive)"
              and plan[gi][1][0][1] == ["icon:open", None, "test_idle", "prod_active"],
              f"{titles} {plan[gi]}")
    finally:
        tracker._connections.clear()

    AppSettings.set_groups({})
    state_a = mgr._current_state()
    time.sleep(0.05)
    AppSettings.set_groups(GROUPS)
    check("changing groups changes the refresh-loop state", mgr._current_state() != state_a)


def test_native_nested_bitmaps():
    print("\n[5] Nested bitmaps on a real HMENU")
    import ctypes
    from ssh_connection.gui.win32_menu_bitmaps import MenuBitmaps, _MENUITEMINFO, MIIM_BITMAP
    user32 = ctypes.windll.user32
    bm = MenuBitmaps()
    MF_POPUP = 0x10
    top, groups, one = (user32.CreatePopupMenu() for _ in range(3))
    user32.AppendMenuW(one, 0, 1, "Apri tutti")
    user32.AppendMenuW(one, 0x800, 0, None)          # separator
    user32.AppendMenuW(one, 0, 2, "host-a")
    user32.AppendMenuW(one, 0, 3, "host-b")
    user32.AppendMenuW(groups, MF_POPUP, one, "Gruppo")
    user32.AppendMenuW(top, MF_POPUP, groups, "Gruppi")

    bm.apply_plan(top, [(0, None, [(None, [None, None, "test_active", "prod_idle"])])])

    def item_bitmap(menu, pos):
        mii = _MENUITEMINFO()
        mii.cbSize = ctypes.sizeof(_MENUITEMINFO)
        mii.fMask = MIIM_BITMAP
        user32.GetMenuItemInfoW(menu, pos, True, ctypes.byref(mii))
        return mii.hbmpItem

    check("grandchild 2 has the green circle", item_bitmap(one, 2) == bm.get("test_active"))
    check("grandchild 3 has the idle square", item_bitmap(one, 3) == bm.get("prod_idle"))
    check("'Apri tutti' has no bitmap", not item_bitmap(one, 0))
    # The old two-level plans keep working
    bm.apply_plan(top, [(0, "test_idle", ["prod_active"])])
    check("flat plans still work", item_bitmap(groups, 0) == bm.get("prod_active"))
    user32.DestroyMenu(top)


class _Recorder:
    def __init__(self):
        self.connected, self.confirms, self.confirm_answer = [], [], True


def test_open_group():
    print("\n[6] \"Apri tutti\": confirmation, order, single flight")
    rec = _Recorder()
    mgr = tim.TrayIconManager()
    mgr.GROUP_OPEN_PAUSE = 0.0
    AppSettings.set_groups(GROUPS)
    real = (SshLauncher._connect_sync, tim.TrayIconManager.confirm_prod_group)
    gate = threading.Event()
    gate.set()

    def fake_connect(host, group=""):
        gate.wait(5)
        rec.connected.append(host)

    def fake_confirm(group, prod):
        rec.confirms.append((group, list(prod)))
        return rec.confirm_answer

    SshLauncher._connect_sync = staticmethod(fake_connect)
    tim.TrayIconManager.confirm_prod_group = staticmethod(fake_confirm)

    def run(group):
        mgr.open_group(group)
        end = time.monotonic() + 5
        while group in mgr._groups_opening and time.monotonic() < end:
            time.sleep(0.02)

    try:
        run("Settlement")
        check("PROD in the group: confirmation asked with the PROD hosts",
              rec.confirms == [("Settlement", ["app-server-pf01"])], str(rec.confirms))
        check("confirmed: every host opened, in group order",
              rec.connected == ["app-server-tf01", "app-server-pf01"], str(rec.connected))

        rec.connected.clear()
        rec.confirms.clear()
        rec.confirm_answer = False
        run("Settlement")
        check("declined: nothing is opened", rec.connected == [] and len(rec.confirms) == 1,
              str(rec.connected))

        AppSettings.set_groups({"Solo test": ["app-server-tf01", "web-server-te01"]})
        rec.confirms.clear()
        run("Solo test")
        check("TEST-only group: no confirmation, all opened",
              rec.confirms == [] and rec.connected == ["app-server-tf01", "web-server-te01"],
              f"{rec.confirms} {rec.connected}")

        import psutil
        tracker.register("app-server-tf01", psutil.Process().pid)
        rec.connected.clear()
        run("Solo test")
        check("already connected hosts are skipped", rec.connected == ["web-server-te01"],
              str(rec.connected))
        tracker._connections.clear()

        # single flight: a second click while the first one runs does nothing
        rec.connected.clear()
        gate.clear()
        mgr.open_group("Solo test")
        time.sleep(0.2)
        mgr.open_group("Solo test")
        gate.set()
        end = time.monotonic() + 5
        while "Solo test" in mgr._groups_opening and time.monotonic() < end:
            time.sleep(0.02)
        check("double click opens the group once",
              rec.connected == ["app-server-tf01", "web-server-te01"], str(rec.connected))

        AppSettings.set_groups({"Fantasma": ["gone-host"]})
        rec.connected.clear()
        run("Fantasma")
        check("group with only missing hosts does nothing", rec.connected == [])
    finally:
        SshLauncher._connect_sync, tim.TrayIconManager.confirm_prod_group = real
        gate.set()
        tracker._connections.clear()


def test_popup():
    print("\n[7] Search popup: group combo, filter, Ctrl+G")
    popup = sd.SearchPopup(host_provider=lambda: ENVS, on_select=lambda h: None)
    popup.start()
    done = threading.Event()
    out = {}

    def on_ui(fn):
        def wrapped():
            try:
                fn()
            finally:
                done.set()
        done.clear()
        popup.run_on_ui(wrapped)
        return done.wait(10)

    def snap():
        out.update(
            hosts=hosts_of(popup._rows), group=popup._var_group.get(),
            manager=popup._group_row.winfo_manager(),
            values=list(popup._group_combo.cget("values")),
            status=popup._var_status.get())

    try:
        # "Apri tutti" above filled the recents: start from clean sections.
        AppSettings.update(favorites=[], recents=[])
        AppSettings.set_groups({})
        popup.show("Tutti")
        time.sleep(0.4)
        on_ui(snap)
        check("no groups: combo hidden, no note under the list",
              out["manager"] == "" and out["status"] == "", str(out))

        AppSettings.set_groups(GROUPS)
        popup.show("Tutti")
        time.sleep(0.4)
        on_ui(snap)
        check("groups: combo shown with 'Tutti i gruppi' first",
              out["manager"] == "pack" and out["values"] == [ALL_GROUPS, "Settlement", "Web"],
              str(out))
        check("all hosts listed at first", len(out["hosts"]) == 6, str(out["hosts"]))

        on_ui(lambda: (popup._var_group.set("Web"), popup._on_group_changed(), snap()))
        check("choosing a group narrows the list", out["hosts"] == ["web-server-te01", "web-server-pe01"],
              str(out["hosts"]))

        on_ui(lambda: (popup._var_group.set(ALL_GROUPS), popup._cycle_group(), snap()))
        check("Ctrl+G moves to the next group", out["group"] == "Settlement"
              and out["hosts"] == ["app-server-tf01", "app-server-pf01"], str(out))
        on_ui(lambda: (popup._cycle_group(), popup._cycle_group(), snap()))
        check("Ctrl+G wraps around to all the groups", out["group"] == ALL_GROUPS, str(out))

        on_ui(lambda: (popup._var_filter.set("settle"), snap()))
        check("typing a group name filters to its hosts",
              out["hosts"] == ["app-server-tf01", "app-server-pf01"], str(out["hosts"]))

        # A choice that is not confirmed with a host is not remembered
        on_ui(lambda: (popup._var_filter.set(""), popup._var_group.set("Web"),
                       popup._on_group_changed(), snap()))
        popup.show("Tutti")
        time.sleep(0.4)
        on_ui(snap)
        check("an unconfirmed group choice is not kept", out["group"] == ALL_GROUPS
              and AppSettings.get("search_group") == "", str(out))

        # Chosen explicitly and confirmed with a host: remembered, like the env
        picked = []
        popup._on_select = picked.append
        on_ui(lambda: (popup._var_group.set("Web"), popup._on_group_changed(),
                       popup._confirm()))
        check("confirming with a group chosen saves it",
              AppSettings.get("search_group") == "Web" and picked
              and picked[0].startswith("web-"),
              f"{AppSettings.get('search_group')} {picked}")
        popup.show("Tutti")
        time.sleep(0.4)
        on_ui(snap)
        check("the saved group is restored at the next open",
              out["group"] == "Web"
              and out["hosts"] == ["web-server-te01", "web-server-pe01"], str(out))

        on_ui(lambda: (popup._var_group.set(ALL_GROUPS), popup._on_group_changed(),
                       popup._confirm()))
        check("choosing 'Tutti i gruppi' and confirming clears it",
              AppSettings.get("search_group") == "")

        AppSettings.update(search_group="Gruppo che non c'e' piu'")
        popup.show("Tutti")
        time.sleep(0.4)
        on_ui(snap)
        check("a saved group that no longer exists falls back to all",
              out["group"] == ALL_GROUPS and len(out["hosts"]) == 6, str(out))
        AppSettings.update(search_group="")
    finally:
        popup.stop()


def main():
    import _gui as gui
    # Never read/write the user's real preferences or ssh config.
    AppSettings.path = TMP / "prefs.json"
    SshConfigParser.get_config_path = staticmethod(lambda: EXAMPLE_CONFIG)
    real_parse = SshConfigParser.parse_ssh_config
    SshConfigParser.parse_ssh_config = staticmethod(
        lambda config_path=None: real_parse(config_path or EXAMPLE_CONFIG))
    try:
        test_rows()
        test_group_name_match()
        test_helpers()
        test_menu()
        test_reconnect_menu()
        test_native_nested_bitmaps()
        test_open_group()
        gui.run(test_popup)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        sys.exit(1)


if __name__ == "__main__":
    main()
