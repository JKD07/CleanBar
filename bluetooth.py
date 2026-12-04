"""Inline BlueZ controls for the GTK quick panel."""

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gio, GLib, Gtk, Pango

from ui import ConnectionDot, Disclosure

_BLUEZ = "org.bluez"
_ADAPTER = "org.bluez.Adapter1"
_DEVICE = "org.bluez.Device1"
_PROPERTIES = "org.freedesktop.DBus.Properties"
_AGENT_PATH = "/org/waybar/QuickPanel/PairingAgent"
_VOID = GLib.VariantType.new("()")
_DEVICE_PROPERTIES = ("Adapter", "Address", "Alias", "Connected", "Name", "Paired")
_AGENT = Gio.DBusNodeInfo.new_for_xml("""
<node><interface name="org.bluez.Agent1">
  <method name="Release"/>
  <method name="Cancel"/>
  <method name="RequestPinCode"><arg type="o"/><arg type="s" direction="out"/></method>
  <method name="RequestPasskey"><arg type="o"/><arg type="u" direction="out"/></method>
  <method name="DisplayPinCode"><arg type="o"/><arg type="s"/></method>
  <method name="DisplayPasskey"><arg type="o"/><arg type="u"/><arg type="q"/></method>
  <method name="RequestConfirmation"><arg type="o"/><arg type="u"/></method>
  <method name="RequestAuthorization"><arg type="o"/></method>
  <method name="AuthorizeService"><arg type="o"/><arg type="s"/></method>
</interface></node>
""").interfaces[0]


def _property(proxy, name):
    value = proxy.get_cached_property(name)
    return value.unpack() if value is not None else None


def _label(text="", style=None, wrap=False):
    label = Gtk.Label(label=text, xalign=0)
    if style:
        label.get_style_context().add_class(style)
    if wrap:
        label.set_line_wrap(True)
        label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        label.set_max_width_chars(36)
    return label


def _error_message(error):
    Gio.DBusError.strip_remote_error(error)
    return error.message


class _BluezConnection:
    """One sender lifetime: closing it releases the resources BlueZ owns for it."""

    def __init__(self):
        self.bus = None
        self.cancel = Gio.Cancellable()

    def open(self, ready):
        def opened(_source, result, _data=None):
            try:
                bus = Gio.DBusConnection.new_for_address_finish(result)
            except GLib.Error as error:
                if not self.cancel.is_cancelled():
                    ready(_error_message(error))
                return
            if self.cancel.is_cancelled():
                bus.close(None, None)
                return
            self.bus = bus
            ready(None)

        try:
            # On Linux this only resolves the environment override or the compiled-in address.
            address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SYSTEM)
        except GLib.Error as error:
            ready(_error_message(error))
            return
        flags = Gio.DBusConnectionFlags
        Gio.DBusConnection.new_for_address(
            address, flags.AUTHENTICATION_CLIENT | flags.MESSAGE_BUS_CONNECTION,
            None, self.cancel, opened,
        )

    def close(self):
        self.cancel.cancel()
        if self.bus is not None:
            self.bus.close(None, None)
            self.bus = None

    def call(self, owner, path, interface, method, done, args=None, timeout=15_000):
        def replied(bus, result, _data=None):
            try:
                bus.call_finish(result)
            except GLib.Error as error:
                if not self.cancel.is_cancelled():
                    done(_error_message(error))
            else:
                if not self.cancel.is_cancelled():
                    done(None)

        # Pin operations to the same daemon that supplied the adapter/device objects.
        self.bus.call(
            owner, path, interface, method, args, _VOID, Gio.DBusCallFlags.NO_AUTO_START,
            timeout, self.cancel, replied,
        )


class _Pairing:
    def __init__(self, owner, device, name, done):
        self._owner = owner
        self._device = device
        self._name = name
        self._done = done
        self._connection = _BluezConnection()
        self._agent_id = 0
        self._pair_sent = False
        self._request = None

        self.widget = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        header = Gtk.Box(spacing=8)
        header.pack_start(_label(f"Pairing with {name}…", wrap=True), True, True, 0)
        cancel = Gtk.Button(label="Cancel pairing", valign=Gtk.Align.CENTER)
        cancel.connect("clicked", lambda _button: self._done("Pairing canceled."))
        header.pack_end(cancel, False, False, 0)
        self.widget.pack_start(header, False, False, 0)
        self._prompt = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.widget.pack_start(self._prompt, False, False, 0)

    def start(self):
        self._connection.open(self._opened)

    def _opened(self, error):
        if error is not None:
            self._done(f"Could not open a pairing connection: {error}", True)
            return
        try:
            self._agent_id = self._connection.bus.register_object(
                _AGENT_PATH, _AGENT, self._agent_call, None, None,
            )
        except GLib.Error as error:
            self._done(f"Could not export the Bluetooth pairing agent: {error.message}", True)
            return
        self._connection.call(
            self._owner, "/org/bluez", "org.bluez.AgentManager1", "RegisterAgent",
            self._registered, GLib.Variant("(os)", (_AGENT_PATH, "KeyboardDisplay")),
        )

    def _registered(self, error):
        if error is not None:
            self._done(f"Could not register the Bluetooth pairing agent: {error}", True)
            return
        self._pair_sent = True
        self._connection.call(
            self._owner, self._device, _DEVICE, "Pair", self._paired, timeout=180_000,
        )

    def _paired(self, error):
        if error is not None:
            self._done(f"Pairing failed: {error}", True)
        else:
            self._done(f"Paired with {self._name}.")

    def close(self):
        self._pair_sent = False
        self._answer()
        if self._agent_id:
            self._connection.bus.unregister_object(self._agent_id)
        # BlueZ cancels unfinished bonding and drops the agent on sender disconnect.
        # Don't send CancelPairing after a bond might already have succeeded.
        self._connection.close()

    def _clear_prompt(self):
        for child in self._prompt.get_children():
            child.destroy()

    def _answer(self, value=None, error="Canceled"):
        request, self._request = self._request, None
        if request is not None:
            if value is None:
                request.return_dbus_error(f"org.bluez.Error.{error}", f"Pairing {error.lower()}.")
            else:
                request.return_value(value)
        self._clear_prompt()

    def _agent_call(self, _bus, sender, _path, _interface, method, parameters, invocation):
        args = parameters.unpack()
        if sender != self._owner:
            invocation.return_dbus_error("org.bluez.Error.Rejected", "Not the pairing service.")
            return
        if method in {"Cancel", "Release"}:
            invocation.return_value(None)
            self._answer()
            if method == "Release":
                self._done("BlueZ released the pairing agent before pairing finished.", True)
            return
        if (not self._pair_sent or args[0] != self._device or self._request is not None
                or method in {"RequestAuthorization", "AuthorizeService"}):
            invocation.return_dbus_error("org.bluez.Error.Rejected", "Not an active pairing request.")
            return

        self._clear_prompt()
        if method in {"DisplayPinCode", "DisplayPasskey"}:
            if method == "DisplayPinCode":
                text = f"Type PIN {args[1]} on the Bluetooth device."
            else:
                text = f"Type passkey {args[1]:06d} on the Bluetooth device ({min(args[2], 6)}/6 entered)."
            self._prompt.pack_start(_label(text, wrap=True), False, False, 0)
            self._prompt.show_all()
            invocation.return_value(None)
            return

        self._request = invocation
        if method == "RequestConfirmation":
            self._prompt.pack_start(
                _label(f"Does {args[1]:06d} match the code on the Bluetooth device?", wrap=True),
                False, False, 0,
            )
            actions = Gtk.Box(spacing=6)
            reject = Gtk.Button(label="Reject")
            reject.connect("clicked", lambda _button: self._answer(error="Rejected"))
            confirm = Gtk.Button(label="Confirm")
            confirm.connect("clicked", lambda _button: self._answer(GLib.Variant("()", ())))
            actions.pack_end(confirm, False, False, 0)
            actions.pack_end(reject, False, False, 0)
            self._prompt.pack_start(actions, False, False, 0)
            self._prompt.show_all()
        else:
            self._entry_prompt(passkey=method == "RequestPasskey")

    def _entry_prompt(self, passkey):
        text = "Enter the passkey (up to 6 digits)." if passkey else "Enter the device's PIN."
        self._prompt.pack_start(_label(text, wrap=True), False, False, 0)
        actions = Gtk.Box(spacing=6)
        entry = Gtk.Entry(max_length=6 if passkey else 16, width_chars=8)
        entry.set_visibility(False)
        entry.set_input_purpose(Gtk.InputPurpose.PIN if passkey else Gtk.InputPurpose.PASSWORD)
        submit = Gtk.Button(label="Submit", sensitive=False)

        def valid(text):
            return text.isascii() and text.isdecimal() if passkey else 1 <= len(text.encode("utf-8")) <= 16

        def submit_code(_widget):
            text = entry.get_text()
            if valid(text):
                value = GLib.Variant("(u)", (int(text),)) if passkey else GLib.Variant("(s)", (text,))
                self._answer(value)

        entry.connect("changed", lambda field: submit.set_sensitive(valid(field.get_text())))
        entry.connect("activate", submit_code)
        submit.connect("clicked", submit_code)
        actions.pack_start(entry, True, True, 0)
        actions.pack_end(submit, False, False, 0)
        self._prompt.pack_start(actions, False, False, 0)
        self._prompt.show_all()
        entry.grab_focus()


class _DeviceRow(Gtk.ListBoxRow):
    def __init__(self, path, clicked):
        super().__init__(activatable=False, selectable=False)
        self._path = path
        self._sort_key = None
        content = Gtk.Box(spacing=8, margin_start=6, margin_end=6, margin_top=4, margin_bottom=4)
        self._dot = ConnectionDot()
        details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        identity = Gtk.Box(spacing=4)
        self._name = _label(style="primary")
        self._name.set_ellipsize(Pango.EllipsizeMode.END)
        self._detail = _label(style="muted")
        self._detail.set_no_show_all(True)
        self._detail.set_ellipsize(Pango.EllipsizeMode.END)
        identity.pack_start(self._name, False, False, 0)
        identity.pack_start(self._dot, False, False, 0)
        details.pack_start(identity, False, False, 0)
        details.pack_start(self._detail, False, False, 0)
        content.pack_start(details, True, True, 0)
        self._button = Gtk.Button(valign=Gtk.Align.CENTER)
        self._button.connect("clicked", lambda _button: clicked(path, self._method))
        content.pack_end(self._button, False, False, 0)
        self.add(content)

    def update(self, name, address, show_address, paired, connected, enabled):
        if self._name.get_text() != name:
            self._name.set_text(name)
        self._dot.set_connection(bool(connected) if paired or connected else None)
        detail = address if show_address else ""
        self._detail.set_visible(bool(detail))
        self.get_accessible().set_description(address)
        if self._detail.get_text() != detail:
            self._detail.set_text(detail)
        self._method = _device_method(paired, connected)
        if self._button.get_label() != self._method:
            self._button.set_label(self._method)
        self._button.set_sensitive(enabled)
        key = (not connected, name.casefold(), self._path)
        if self._sort_key != key:
            self._sort_key = key
            if self.get_parent() is not None:
                self.changed()

    @staticmethod
    def compare(first, second, *_data):
        return (first._sort_key > second._sort_key) - (first._sort_key < second._sort_key)


def _device_method(paired, connected):
    return ("Disconnect" if connected else "Connect") if paired else "Pair"


class Bluetooth(Gtk.Box):
    """Bluetooth power, discovery, connections, and explicit pairing."""

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._connection = None
        self._manager = None
        self._manager_handlers = ()
        self._owner = None
        self._adapter = None
        self._powered = False
        self._operation = None
        self._scan = None
        self._scan_error = None
        self._seen = set()
        self._pairing = None
        self._update_id = 0
        self._rows = {}

        header = Gtk.Box(spacing=8)
        header.pack_start(_label("Bluetooth", "section-title"), True, True, 0)
        self._power = Gtk.Switch(valign=Gtk.Align.CENTER, sensitive=False)
        self._power.get_style_context().add_class("compact-radio")
        self._power.get_accessible().set_name("Bluetooth")
        self._power_handler = self._power.connect("state-set", self._toggle_power)
        header.pack_end(self._power, False, False, 0)
        self.pack_start(header, False, False, 0)

        self._status = _label(wrap=True)
        self._status.set_no_show_all(True)
        self.pack_start(self._status, False, False, 0)
        self._pair_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.pack_start(self._pair_box, False, False, 0)

        scroller = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, max_content_height=225,
                                      propagate_natural_height=True)
        self._scroller = scroller
        contents = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        contents.pack_start(_label("Paired devices", "section-title"), False, False, 0)
        self._paired, _ = self._device_list(contents, "No paired devices.")
        nearby_content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._scan_status = _label(style="error", wrap=True)
        self._scan_status.set_no_show_all(True)
        nearby_content.pack_start(self._scan_status, False, False, 0)
        self._nearby, self._nearby_status = self._device_list(nearby_content, "")
        self._discovery = Disclosure("Nearby devices", nearby_content)
        contents.pack_start(self._discovery, False, False, 0)
        scroller.add(contents)
        scroller.show_all()
        scroller.set_no_show_all(True)
        scroller.hide()
        self.pack_start(scroller, True, True, 0)
        self.connect("destroy", lambda _widget: self.set_active(False))

    @staticmethod
    def _device_list(parent, empty):
        devices = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        devices.set_sort_func(_DeviceRow.compare)
        placeholder = _label(empty, "muted", wrap=True)
        placeholder.show()
        devices.set_placeholder(placeholder)
        parent.pack_start(devices, False, False, 0)
        return devices, placeholder

    def set_active(self, active: bool):
        if active == (self._connection is not None):
            return
        if active:
            self._message("Loading Bluetooth…")
            connection = self._connection = _BluezConnection()
            connection.open(lambda error: self._opened(connection, error))
            return

        if self._update_id:
            GLib.source_remove(self._update_id)
            self._update_id = 0
        if self._manager is not None:
            for handler in self._manager_handlers:
                self._manager.disconnect(handler)
            self._manager = None
            self._manager_handlers = ()
        self._connection.close()  # BlueZ stops our discovery session, even if StartDiscovery is in flight.
        self._connection = None
        self._owner = self._adapter = None
        self._reset_adapter()
        self._render()

    def _opened(self, connection, error):
        if error is not None:
            self._message(f"Could not reach the Bluetooth system bus: {error}", True)
            return

        def ready(_source, result, _data=None):
            try:
                manager = Gio.DBusObjectManagerClient.new_finish(result)
            except GLib.Error as error:
                if self._connection is connection:
                    self._message(f"Could not load Bluetooth: {_error_message(error)}", True)
                return
            if self._connection is not connection:
                return
            self._manager = manager
            self._manager_handlers = (
                manager.connect("object-added", self._object_added),
                manager.connect("object-removed", self._object_removed),
                manager.connect("interface-added", self._interface_changed),
                manager.connect("interface-removed", self._interface_changed),
                manager.connect("interface-proxy-properties-changed", self._properties_changed),
                manager.connect("notify::name-owner", self._manager_changed),
            )
            self._refresh()

        Gio.DBusObjectManagerClient.new(
            connection.bus, Gio.DBusObjectManagerClientFlags.DO_NOT_AUTO_START,
            _BLUEZ, "/", None, None, connection.cancel, ready,
        )

    def _message(self, text, error=False):
        self._status.set_text(text)
        style = self._status.get_style_context()
        style.remove_class("muted" if error else "error")
        style.add_class("error" if error else "muted")
        self._status.set_visible(bool(text))

    def _queue_refresh(self):
        if not self._update_id:
            self._update_id = GLib.idle_add(self._refresh)

    def _manager_changed(self, *_args):
        self._queue_refresh()

    def _object_added(self, _manager, obj):
        if self._scan is not None:
            device = obj.get_interface(_DEVICE)
            if device is not None and _property(device, "Adapter") == self._adapter.get_object_path():
                self._seen.add(obj.get_object_path())
        self._queue_refresh()

    def _object_removed(self, _manager, obj):
        self._seen.discard(obj.get_object_path())
        self._queue_refresh()

    def _interface_changed(self, _manager, obj, interface):
        if interface.get_interface_name() == _DEVICE:
            if obj.get_interface(_DEVICE) is None:
                self._seen.discard(obj.get_object_path())
            else:
                self._object_added(_manager, obj)
        self._queue_refresh()

    def _properties_changed(self, _manager, obj, proxy, changed, invalidated):
        def has(key):
            return key in invalidated or changed.lookup_value(key) is not None

        interface = proxy.get_interface_name()
        if interface == _ADAPTER:
            if proxy != self._adapter or not has("Powered"):
                return
            if not _property(proxy, "Powered"):
                self._scan = self._scan_error = None
                self._seen.clear()
        elif interface == _DEVICE:
            # RSSI changes don't affect rows that are already visible unless RSSI vanishes.
            if not any(map(has, _DEVICE_PROPERTIES)) and not (
                "RSSI" in invalidated or (obj.get_object_path() not in self._rows and has("RSSI"))
            ):
                return
        else:
            return
        self._queue_refresh()

    def _reset_adapter(self):
        self._scan = self._scan_error = None
        self._seen.clear()
        self._operation = None
        self._powered = False
        self._close_pairing()

    def _refresh(self):
        self._update_id = 0
        owner = self._manager.get_name_owner()
        objects = self._manager.get_objects() if owner else ()
        adapters = [proxy for obj in objects if (proxy := obj.get_interface(_ADAPTER)) is not None]
        # Keep the current controller if another one is plugged in mid-session.
        adapter = self._adapter if self._adapter in adapters else min(
            adapters, key=lambda proxy: (not _property(proxy, "Powered"), proxy.get_object_path()), default=None,
        )
        if owner != self._owner or adapter != self._adapter:
            self._owner, self._adapter = owner, adapter
            self._reset_adapter()
            if adapter is not None:
                self._message("")
        if adapter is None:
            self._message("No Bluetooth adapter found." if owner else "Bluetooth service is unavailable.")
        else:
            powered = bool(_property(adapter, "Powered"))
            if not powered:
                self._scan = self._scan_error = None
                self._seen.clear()
                if self._pairing is not None:
                    self._close_pairing()
                    self._message("Bluetooth was turned off during pairing.", True)
            self._powered = powered
            if powered and self._scan is None:
                self._start_discovery()
        self._render(objects)
        return GLib.SOURCE_REMOVE

    def _start_discovery(self):
        scan = self._scan = object()

        def started(error):
            if self._scan is scan and error is not None:
                self._scan_error = f"Could not discover nearby devices: {error}"
                self._queue_refresh()

        self._connection.call(
            self._owner, self._adapter.get_object_path(), _ADAPTER, "StartDiscovery", started,
        )

    @property
    def _busy(self):
        return self._operation is not None or self._pairing is not None

    def _render(self, objects=()):
        self._scroller.set_visible(self._adapter is not None)
        busy = self._busy
        with self._power.handler_block(self._power_handler):
            self._power.set_active(self._powered)
            self._power.set_state(self._powered)
        self._power.set_sensitive(self._adapter is not None and not busy)
        self._discovery.set_visible(self._powered)
        self._scan_status.set_text(self._scan_error or "")
        self._scan_status.set_visible(self._scan_error is not None)
        self._nearby_status.set_text(
            "No nearby devices." if self._scan_error else
            "Looking for nearby devices…" if self._powered else
            "Turn Bluetooth on to discover devices."
        )

        visible = set()
        devices = []
        seen_names = set()
        duplicate_names = set()
        if self._adapter is not None:
            adapter_path = self._adapter.get_object_path()
            for obj in objects:
                device = obj.get_interface(_DEVICE)
                if device is None or _property(device, "Adapter") != adapter_path:
                    continue
                path = obj.get_object_path()
                paired, connected = _property(device, "Paired"), _property(device, "Connected")
                if not paired and not (self._powered and (
                    connected or path in self._seen or _property(device, "RSSI") is not None
                )):
                    continue
                address = _property(device, "Address") or ""
                name = _property(device, "Alias") or _property(device, "Name") or address or "Bluetooth device"
                folded = name.casefold()
                if folded in seen_names:
                    duplicate_names.add(folded)
                seen_names.add(folded)
                devices.append((path, name, address, paired, connected))
        for path, name, address, paired, connected in devices:
            visible.add(path)
            row = self._rows.get(path)
            if row is None:
                row = self._rows[path] = _DeviceRow(path, self._device_clicked)
            show_address = bool(address and name != address and name.casefold() in duplicate_names)
            row.update(name, address, show_address, paired, connected, self._powered and not busy)
            group = self._paired if paired else self._nearby
            previous = row.get_parent()
            if previous is not group:
                if previous is not None:
                    previous.remove(row)
                group.add(row)
                row.show_all()
        for path in self._rows.keys() - visible:
            self._rows.pop(path).destroy()
        self._discovery.set_count(len(self._nearby.get_children()))

    def _toggle_power(self, _switch, enabled):
        if self._busy:
            return True
        adapter = self._adapter
        if bool(_property(adapter, "Powered")) != self._powered:
            self._queue_refresh()
            return True
        self._operate(
            adapter.get_object_path(), _PROPERTIES, "Set", "Could not change Bluetooth power",
            GLib.Variant("(ssv)", (_ADAPTER, "Powered", GLib.Variant("b", enabled))),
        )
        return True

    def _device_clicked(self, path, method):
        if self._busy or not _property(self._adapter, "Powered"):
            return
        device = self._manager.get_interface(path, _DEVICE)
        if device is None:
            return
        if method != _device_method(_property(device, "Paired"), _property(device, "Connected")):
            self._queue_refresh()
            return
        if method != "Pair":
            self._operate(path, _DEVICE, method, f"Could not {method.lower()} the device")
        else:
            name = _property(device, "Alias") or _property(device, "Address") or "Bluetooth device"
            self._message("")
            self._pairing = _Pairing(self._owner, path, name, self._pair_finished)
            self._pair_box.pack_start(self._pairing.widget, False, False, 0)
            self._pairing.widget.show_all()
            self._queue_refresh()
            self._pairing.start()

    def _operate(self, path, interface, method, error_prefix, args=None):
        operation = self._operation = object()
        self._message("Working…")
        self._queue_refresh()

        def done(error):
            if self._operation is operation:
                self._operation = None
                self._message(f"{error_prefix}: {error}" if error is not None else "", error is not None)
                self._queue_refresh()

        self._connection.call(
            self._owner, path, interface, method, done, args, timeout=60_000 if method == "Connect" else 15_000,
        )

    def _close_pairing(self):
        pairing, self._pairing = self._pairing, None
        if pairing is not None:
            pairing.close()
            pairing.widget.destroy()

    def _pair_finished(self, message, error=False):
        self._close_pairing()
        self._message(message, error)
        self._queue_refresh()
