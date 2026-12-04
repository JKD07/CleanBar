#!/usr/bin/env python3
import json
import subprocess
import sys

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
from gi.repository import Gdk, Gio, GLib, Gtk, GtkLayerShell

from bluetooth import Bluetooth
from wifi import Wifi

POWER = "org.freedesktop.UPower.PowerProfiles"
POWER_PATH = "/org/freedesktop/UPower/PowerProfiles"
PROFILES = {
    "power-saver": "Power Saver",
    "balanced": "Balanced",
    "performance": "Performance",
}

CSS = b"""
window.hypr-control { background: transparent; }
#quick-settings {
    background: #100e0e;
    color: #d1cdce;
    border-radius: 9px;
}
#quick-settings, #quick-settings * {
    font-family: "Noto Sans", sans-serif;
    font-size: 12px;
    font-weight: 400;
}
#quick-settings .section-title { color: #eeeaea; font-size: 13px; font-weight: 600; }
#quick-settings .primary { color: #ded9db; font-weight: 500; }
#quick-settings .tabs button {
    min-height: 0;
    padding: 5px 8px;
    border: 0;
    border-radius: 0;
    background: transparent;
    box-shadow: none;
    color: #a7a3a4;
}
#quick-settings .tabs button:hover { color: white; }
#quick-settings .tabs button:checked {
    background: alpha(#d1cdce, 0.06);
    color: white;
}
#quick-settings .panel-icon { font-family: "Phosphor"; }
#quick-settings .tabs .panel-icon, #quick-settings label.signal-icon { font-size: 15px; }
#quick-settings .tabs .bluetooth-icon { font-size: 13px; }
#quick-settings .muted { color: #a7a3a4; }
#quick-settings label.muted, #quick-settings scale mark label { font-size: 11px; }
#quick-settings .error { color: #ffacac; }
#quick-settings button, #quick-settings entry {
    color: inherit;
    background: alpha(#d1cdce, 0.06);
    border: 0;
    border-radius: 4px;
    box-shadow: none;
    text-shadow: none;
}
#quick-settings button { min-height: 0; padding: 3px 7px; }
#quick-settings button:hover, #quick-settings button:checked {
    background: alpha(#d1cdce, 0.17);
    color: #fff;
}
#quick-settings button:disabled { color: #858183; }
#quick-settings list, #quick-settings viewport {
    background: transparent;
    color: inherit;
}
#quick-settings list > placeholder { padding: 4px 6px; }
#quick-settings list row { background: transparent; border-radius: 3px; }
#quick-settings list row:hover { background: alpha(#d1cdce, 0.08); }
#quick-settings button.disclosure {
    background: transparent;
    color: #bdb7b9;
    padding: 5px 6px;
}
#quick-settings button.disclosure label { font-weight: 500; }
#quick-settings button.disclosure:hover { background: alpha(#d1cdce, 0.06); }
#quick-settings button:focus, #quick-settings entry:focus,
#quick-settings switch:focus { outline-color: #777274; }
#quick-settings scrollbar slider {
    min-width: 3px;
    min-height: 18px;
    border: 0;
    border-radius: 4px;
    background: alpha(#d1cdce, 0.28);
}
#quick-settings .connection-dot { border-radius: 50%; }
#quick-settings .connection-dot.disconnected { background-color: #e87578; }
#quick-settings .connection-dot.connected {
    background-color: #7ed99a;
    box-shadow: 0 0 3px rgba(126, 217, 154, 0.45);
}
.animate-status #quick-settings .connection-dot.connected {
    animation: connection-pulse 2.8s ease-in-out infinite;
}
@keyframes connection-pulse {
    50% { background-color: #54a772; box-shadow: 0 0 1px rgba(126, 217, 154, 0.18); }
}
#quick-settings .compact-radio {
    min-width: 24px;
    min-height: 12px;
    padding: 0;
    border: 0;
    border-radius: 12px;
    background: #272425;
    color: transparent;
    box-shadow: none;
}
#quick-settings .compact-radio:checked { background: #776f71; }
#quick-settings .compact-radio slider {
    min-width: 9px;
    min-height: 9px;
    margin: 1px;
    border: 0;
    border-radius: 50%;
    background: #e2ddde;
    box-shadow: none;
}
#quick-settings .compact-radio:disabled { opacity: 0.55; }
#quick-settings scale trough {
    min-height: 3px;
    border: 0;
    border-radius: 4px;
    background: #494345;
    box-shadow: none;
}
#quick-settings scale highlight {
    border: 0;
    border-radius: 4px;
    background: #a7a3a4;
    box-shadow: none;
}
#quick-settings scale slider {
    min-width: 12px;
    min-height: 12px;
    border: 0;
    border-radius: 50%;
    background: #e2ddde;
    box-shadow: none;
}
#quick-settings scale marks { color: #a7a3a4; }
"""


class Power(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.proxy = None
        self.pending = False
        self.status = Gtk.Label(label="Loading power profiles…", xalign=0, wrap=True)
        self.status.get_style_context().add_class("section-title")
        self.pack_start(self.status, False, False, 0)
        self.profiles = ()
        self.current = None
        self.dragging = False
        self.commit_id = 0
        self.slider = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 1)
        self.slider.set_digits(0)
        self.slider.set_round_digits(0)
        self.slider.set_draw_value(False)
        self.slider.get_accessible().set_name("Power profile")
        self.slider.set_no_show_all(True)
        self.slider.connect("format-value", self.format_profile)
        self.slider.connect("button-press-event", self.drag_started)
        self.slider.connect("button-release-event", self.drag_finished)
        self.slider_handler = self.slider.connect("value-changed", self.preview)
        self.pack_start(self.slider, False, False, 0)
        self.connect("destroy", self.stop_commit)
        Gio.DBusProxy.new_for_bus(
            Gio.BusType.SYSTEM, Gio.DBusProxyFlags.DO_NOT_AUTO_START,
            None, POWER, POWER_PATH, POWER, None, self.ready,
        )

    def format_profile(self, _slider, value):
        return PROFILES[self.profiles[round(value)]] if self.profiles else ""

    def drag_started(self, _slider, event):
        if event.button in (1, 2):
            self.dragging = True
        return False

    def drag_finished(self, _slider, event):
        if event.button in (1, 2) and self.dragging:
            self.dragging = False
            self.queue_commit()
        return False

    def preview(self, slider):
        if self.profiles:
            title = self.format_profile(slider, slider.get_value())
            self.status.set_text(title)
            slider.get_accessible().set_description(title)
            if not self.dragging:
                self.queue_commit()

    def queue_commit(self):
        if not self.commit_id:
            self.commit_id = GLib.idle_add(self.choose)

    def stop_commit(self, *_):
        if self.commit_id:
            GLib.source_remove(self.commit_id)
            self.commit_id = 0

    def ready(self, _source, result):
        try:
            self.proxy = Gio.DBusProxy.new_for_bus_finish(result)
        except GLib.Error as error:
            self.render(f"Power profiles unavailable: {error.message}")
            return
        self.proxy.connect("g-properties-changed", lambda *_: self.render())
        self.proxy.connect("notify::g-name-owner", lambda *_: self.render())
        self.render()

    def render(self, error=None):
        connected = self.proxy and self.proxy.get_name_owner()
        profiles = self.proxy.get_cached_property("Profiles") if connected else None
        active = self.proxy.get_cached_property("ActiveProfile") if connected else None
        supported = {item["Profile"] for item in profiles.unpack()} if profiles else set()
        options = tuple(profile for profile in PROFILES if profile in supported)
        if options != self.profiles:
            self.profiles = options
            self.dragging = False
            self.stop_commit()
            with self.slider.handler_block(self.slider_handler):
                self.slider.clear_marks()
                self.slider.set_range(0, max(1, len(options) - 1))
                for position, profile in enumerate(options):
                    self.slider.add_mark(position, Gtk.PositionType.BOTTOM, PROFILES[profile])
        self.current = active.unpack() if active else None
        self.slider.set_visible(len(options) > 1)
        self.slider.set_sensitive(self.current in options and not self.pending)
        if self.dragging:
            return
        if self.current in options:
            with self.slider.handler_block(self.slider_handler):
                self.slider.set_value(options.index(self.current))
            self.slider.get_accessible().set_description(PROFILES[self.current])
        if error:
            text = error
        elif not options:
            text = "Power profiles are unavailable."
        elif self.pending:
            text = "Changing power profile…"
        else:
            text = PROFILES.get(self.current, "Current power profile unavailable.")
        self.status.set_text(text)
        styles = self.status.get_style_context()
        if error:
            styles.add_class("error")
        else:
            styles.remove_class("error")

    def choose(self):
        self.commit_id = 0
        if not self.slider.get_sensitive():
            return GLib.SOURCE_REMOVE
        profile = self.profiles[round(self.slider.get_value())]
        if profile == self.current:
            self.render()
            return GLib.SOURCE_REMOVE
        self.pending = True
        self.slider.set_sensitive(False)
        self.status.set_text(f"Switching to {PROFILES[profile]}…")
        value = GLib.Variant("(ssv)", (POWER, "ActiveProfile", GLib.Variant("s", profile)))
        self.proxy.call("org.freedesktop.DBus.Properties.Set", value,
                        Gio.DBusCallFlags.NONE, 8000, None, self.changed)
        return GLib.SOURCE_REMOVE

    def changed(self, proxy, result):
        self.pending = False
        try:
            proxy.call_finish(result)
        except GLib.Error as error:
            self.render(f"Could not change profile: {error.message}")
        else:
            self.render()


def hyprctl(command):
    return json.loads(subprocess.check_output(["hyprctl", "-j", command], text=True, timeout=1))


def placement(display):
    cursor = hyprctl("cursorpos")
    monitors = hyprctl("monitors")
    layers = hyprctl("layers")
    focused = next(monitor for monitor in monitors if monitor["focused"])
    x, y = cursor["x"], cursor["y"]
    for i in range(display.get_n_monitors()):
        output = display.get_monitor(i)
        bounds = output.get_geometry()
        if bounds.x <= x < bounds.x + bounds.width and bounds.y <= y < bounds.y + bounds.height:
            break
    else:
        output = display.get_primary_monitor() or display.get_monitor(0)
        bounds = output.get_geometry()
    name = next((monitor["name"] for monitor in monitors
                 if (monitor["x"], monitor["y"]) == (bounds.x, bounds.y)), focused["name"])
    surfaces = layers.get(name, {}).get("levels", {})
    bars = [layer for level in surfaces.values() for layer in level if layer["namespace"] == "waybar"]
    if not bars:
        return output, 6, 24
    # Hyprland reports layer geometry in monitor-local logical coordinates.
    bar = min(bars, key=lambda layer: abs(layer["y"] + layer["h"] / 2 - (y - bounds.y)))
    right = bounds.width - (bar["x"] + bar["w"])
    top = bar["y"] + bar["h"]
    return output, max(0, right), max(0, top) + 4


class Panel(Gtk.ApplicationWindow):
    def __init__(self, app, monitor, right, top):
        super().__init__(application=app, title="Quick Settings", decorated=False)
        self.get_style_context().add_class("hypr-control")
        if self.get_settings().get_property("gtk-enable-animations"):
            self.get_style_context().add_class("animate-status")
        self.set_app_paintable(True)
        screen = self.get_screen()
        self.set_visual(screen.get_rgba_visual() or screen.get_system_visual())
        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, "hypr-control")
        GtkLayerShell.set_monitor(self, monitor)
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        # Cover the bar too: a second click on the launcher follows the outside-click path.
        GtkLayerShell.set_exclusive_zone(self, -1)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.EXCLUSIVE)
        for edge in (GtkLayerShell.Edge.TOP, GtkLayerShell.Edge.BOTTOM,
                     GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.RIGHT):
            GtkLayerShell.set_anchor(self, edge, True)

        overlay = Gtk.Overlay()
        backdrop = Gtk.EventBox(visible_window=False)
        backdrop.connect("button-press-event", self.dismiss)
        overlay.add(backdrop)
        card = Gtk.EventBox(halign=Gtk.Align.END, valign=Gtk.Align.START,
                            margin_end=right, margin_top=top, width_request=320)
        card.set_name("quick-settings")
        overlay.add_overlay(card)
        self.add(overlay)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=10)
        card.add(body)

        self.current = None
        self.pages = {}
        self.tabs = []
        switcher = Gtk.Box(homogeneous=True, spacing=5)
        switcher.get_style_context().add_class("tabs")
        body.pack_start(switcher, False, False, 0)
        self.stack = Gtk.Stack(vhomogeneous=False, hhomogeneous=False)
        body.pack_start(self.stack, False, False, 0)
        group = None
        for title, icon, factory in (("Wi-Fi", "\ue4ea", Wifi), ("Bluetooth", "\ue0da", Bluetooth),
                                     ("Battery", "\ue0c6", Power)):
            button = Gtk.RadioButton.new_from_widget(group)
            label = Gtk.Label(label=icon)
            label.get_style_context().add_class("panel-icon")
            if factory is Bluetooth:
                label.get_style_context().add_class("bluetooth-icon")
            button.add(label)
            button.get_accessible().set_name(title)
            button.set_mode(False)
            button.connect("toggled", self.select, factory)
            self.tabs.append(button)
            if factory is Bluetooth:
                default = button
            switcher.pack_start(button, True, True, 0)
            if group is None:
                group = button
        default.set_active(True)
        self.connect("destroy", self.deactivate)
        self.connect("key-press-event", self.key_pressed)
        self.show_all()

    def navigate(self, offset):
        index = next(i for i, button in enumerate(self.tabs) if button.get_active())
        self.tabs[(index + offset) % len(self.tabs)].set_active(True)

    def select(self, button, factory):
        if not button.get_active() or self.current is self.pages.get(factory, False):
            return
        self.deactivate()
        if factory not in self.pages:
            page = factory()
            page.show()
            self.stack.add_named(page, factory.__name__)
            self.pages[factory] = page
        self.current = self.pages[factory]
        self.stack.set_visible_child(self.current)
        self.current.show_all()
        if hasattr(self.current, "set_active"):
            self.current.set_active(True)

    def deactivate(self, *_):
        if hasattr(self.current, "set_active"):
            self.current.set_active(False)

    def dismiss(self, *_):
        self.destroy()
        return True

    def key_pressed(self, _window, event):
        if event.keyval == Gdk.KEY_Escape:
            return self.dismiss()
        return False


def activate(app):
    opened = app.get_active_window()
    if opened:
        opened.destroy()
        return
    try:
        display = Gdk.Display.get_default()
        if display is None or not GtkLayerShell.is_supported():
            raise RuntimeError("Hyprland's Wayland layer shell is unavailable")
        output, right, top = placement(display)
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError) as error:
        print(f"Quick Settings: {error}", file=sys.stderr)
        return
    provider = Gtk.CssProvider()
    provider.load_from_data(CSS)
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider,
                                             Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    Panel(app, output, right, top)


if __name__ == "__main__":
    app = Gtk.Application(application_id="dev.hyprcontrol.QuickSettings")

    def navigate(_action, _parameter, offset):
        window = app.get_active_window()
        if window is not None:
            window.navigate(offset)

    for name, offset in (("previous-tab", -1), ("next-tab", 1)):
        action = Gio.SimpleAction.new(name, None)
        action.connect("activate", navigate, offset)
        app.add_action(action)
    app.connect("activate", activate)
    sys.exit(app.run(sys.argv))
