from gi.repository import Gtk


class ConnectionDot(Gtk.DrawingArea):
    def __init__(self):
        super().__init__(width_request=11, height_request=11, valign=Gtk.Align.CENTER)
        self.get_style_context().add_class("connection-dot")
        self.set_no_show_all(True)
        self.connected = None

    def do_draw(self, context):
        diameter = 5
        x = (self.get_allocated_width() - diameter) / 2
        y = (self.get_allocated_height() - diameter) / 2
        Gtk.render_background(self.get_style_context(), context, x, y, diameter, diameter)
        return False

    def set_connection(self, connected):
        if self.connected == connected:
            return
        self.connected = connected
        style = self.get_style_context()
        for state, name in ((True, "connected"), (False, "disconnected")):
            if connected is state:
                style.add_class(name)
            else:
                style.remove_class(name)
        description = {True: "Connected", False: "Disconnected", None: ""}[connected]
        self.get_accessible().set_name(description)
        self.set_visible(connected is not None)


class Disclosure(Gtk.Box):
    def __init__(self, title, child):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.title = title
        self.button = Gtk.ToggleButton()
        self.button.get_style_context().add_class("disclosure")
        content = Gtk.Box(spacing=8)
        self.label = Gtk.Label(label=title, xalign=0)
        content.pack_start(self.label, True, True, 0)
        self.arrow = Gtk.Label()
        self.arrow.get_style_context().add_class("panel-icon")
        content.pack_end(self.arrow, False, False, 0)
        self.button.add(content)
        self.pack_start(self.button, False, False, 0)
        self.revealer = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN,
                                     transition_duration=140)
        self.revealer.add(child)
        self.pack_start(self.revealer, False, False, 0)
        self.button.connect("toggled", self._toggle)
        self._toggle(self.button)

    def set_count(self, count):
        self.label.set_text(f"{self.title} · {count}" if count else self.title)

    def _toggle(self, button):
        expanded = button.get_active()
        self.arrow.set_text("\ue136" if expanded else "\ue13a")
        self.revealer.set_reveal_child(expanded)
        button.get_accessible().set_name(self.title)
        button.get_accessible().set_description("Expanded" if expanded else "Collapsed")
