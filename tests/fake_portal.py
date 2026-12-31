"""假的 xdg-desktop-portal：用系统的 python3 跑（要 python3-dbus、python3-gi）。

    python3 fake_portal.py <图片> <回答码>

准备好了打一行 ready。每次请求都抄一份图片给出去，和真的一样。
"""

import shutil
import sys
import tempfile

import dbus
import dbus.mainloop.glib
import dbus.service
from gi.repository import GLib

picture, code = sys.argv[1], int(sys.argv[2])


class Request(dbus.service.Object):
    @dbus.service.signal("org.freedesktop.portal.Request", signature="ua{sv}")
    def Response(self, response, results):
        pass


class Portal(dbus.service.Object):
    @dbus.service.method("org.freedesktop.portal.Screenshot", in_signature="sa{sv}",
                         out_signature="o", sender_keyword="sender")
    def Screenshot(self, _parent, options, sender=None):
        assert options["interactive"] == False                              # noqa: E712
        path = "/org/freedesktop/portal/desktop/request/{}/{}".format(
            sender[1:].replace(".", "_"), options["handle_token"])
        request = Request(self.connection, path)
        copy = tempfile.mktemp(prefix="截图 ", suffix=".png")
        shutil.copy(picture, copy)
        results = {"uri": GLib.filename_to_uri(copy)} if code == 0 else {}
        GLib.timeout_add(200, lambda: request.Response(
            dbus.UInt32(code), dbus.Dictionary(results, signature="sv")))
        return dbus.ObjectPath(path)


dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
bus = dbus.SessionBus()
name = dbus.service.BusName("org.freedesktop.portal.Desktop", bus)
portal = Portal(bus, "/org/freedesktop/portal/desktop")
print("ready", flush=True)
GLib.MainLoop().run()
