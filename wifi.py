from collections import defaultdict
from dataclasses import dataclass

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("NM", "1.0")
from gi.repository import Gio, GLib, GObject, Gtk, NM, Pango

from ui import ConnectionDot, Disclosure


_AP_FLAGS = getattr(NM, "80211ApFlags")
_AP_SECURITY = getattr(NM, "80211ApSecurityFlags")
_MODE = getattr(NM, "80211Mode")
_PERSONAL_KEY_MGMT = {"wpa-psk", "sae"}
_SCAN_INTERVAL = 25_000_000  # GLib monotonic microseconds
_SCAN_TIMEOUT = 12_000_000
_SCAN_READY = {NM.DeviceState.DISCONNECTED, NM.DeviceState.ACTIVATED, NM.DeviceState.FAILED}

_SIGNAL_ICONS = "\ue4f0\ue4ec\ue4ee\ue4ea"

_SECURITY_LABELS = {
    "open": "Open",
    "personal": "Personal password",
    "enterprise": "Enterprise · use system settings",
    "owe": "Enhanced Open · use system settings",
    "other": "Unsupported security · use system settings",
    "mode": "Unsupported network type · use system settings",
}


def _security(ap):
    if ap.get_mode() != _MODE.INFRA:
        return "mode"
    flags = ap.get_wpa_flags() | ap.get_rsn_flags()
    if flags & (_AP_SECURITY.KEY_MGMT_PSK | _AP_SECURITY.KEY_MGMT_SAE):
        return "personal"
    if flags & (_AP_SECURITY.KEY_MGMT_802_1X | _AP_SECURITY.KEY_MGMT_EAP_SUITE_B_192):
        return "enterprise"
    if flags & (_AP_SECURITY.KEY_MGMT_OWE | _AP_SECURITY.KEY_MGMT_OWE_TM):
        return "owe"
    if flags or ap.get_flags() & _AP_FLAGS.PRIVACY:
        return "other"
    return "open"


def _ssid_bytes(ap):
    ssid = ap.get_ssid()
    return ssid.get_data() if ssid is not None else b""


def _ssid_name(raw):
    name = NM.utils_ssid_to_utf8(raw) or "Unnamed network"
    return "".join(char if char.isprintable() else "�" for char in name)


def _key_mgmt(ap, profile):
    if profile is not None:
        setting = profile.get_setting_wireless_security()
        return setting.get_key_mgmt() if setting is not None else None
    if (ap.get_wpa_flags() | ap.get_rsn_flags()) & _AP_SECURITY.KEY_MGMT_PSK:
        return "wpa-psk"
    return "sae"


def _denied(error):
    return (
        error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.PERMISSION_DENIED)
        or error.matches(Gio.dbus_error_quark(), Gio.DBusError.ACCESS_DENIED)
        or error.matches(NM.ManagerError.quark(), NM.ManagerError.PERMISSIONDENIED)
        or error.matches(NM.SettingsError.quark(), NM.SettingsError.PERMISSIONDENIED)
    )


def _label(text="", style=None):
    label = Gtk.Label(label=text, xalign=0)
    if style:
        label.get_style_context().add_class(style)
    return label


@dataclass(frozen=True)
class _Network:
    device: NM.DeviceWifi
    ap: NM.AccessPoint
    profile: NM.RemoteConnection | None
    connected: bool


@dataclass
class _Attempt:
    key: tuple[bytes, str]
    device: NM.DeviceWifi
    personal: bool
    active: NM.ActiveConnection | None = None
    handler: int = 0


class Wifi(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._active = False
        self._destroyed = False
        self._starting = False
        self._client = None
        self._lifetime = Gio.Cancellable()
        self._client_signals = []
        self._device_signals = {}
        self._timer = self._refresh_source = 0
        self._radio_pending = None
        self._attempt = None
        self._password_target = self._retry_key = None
        self._notice = ""
        self._networks = {}
        self._rows = {}
        self._next_scan = 0
        self._scan_cancel = None
        self._scan_waiting = {}
        self._scan_deadline = 0
        self._scan_completed = False
        self._scan_error = self._scan_notice = ""

        header = Gtk.Box(spacing=8)
        header.pack_start(_label("Wi-Fi", "section-title"), True, True, 0)
        self._switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._switch.get_style_context().add_class("compact-radio")
        self._switch.get_accessible().set_name("Wi-Fi")
        self._switch_handler = self._switch.connect("state-set", self._set_radio)
        header.pack_start(self._switch, False, False, 0)
        self.pack_start(header, False, False, 0)

        summary = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, margin_start=6)
        self._identity = Gtk.Box(spacing=4)
        self._name = _label(style="primary")
        self._name.set_ellipsize(Pango.EllipsizeMode.END)
        self._dot = ConnectionDot()
        self._identity.pack_start(self._name, False, False, 0)
        self._identity.pack_start(self._dot, False, False, 0)
        self._identity.show_all()
        self._identity.set_no_show_all(True)
        self._identity.hide()
        summary.pack_start(self._identity, False, False, 0)
        self._status = _label("Loading Wi-Fi…", "muted")
        self._status.set_line_wrap(True)
        self._status.set_max_width_chars(40)
        self._status.set_no_show_all(True)
        self._status.show()
        summary.pack_start(self._status, False, False, 0)
        self.pack_start(summary, False, False, 0)
        self._message = _label(style="error")
        self._message.set_line_wrap(True)
        self._message.set_max_width_chars(40)
        self._message.set_no_show_all(True)
        self.pack_start(self._message, False, False, 0)

        self._prompt = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self._prompt_label = _label()
        self._prompt_label.set_ellipsize(Pango.EllipsizeMode.END)
        self._prompt.pack_start(self._prompt_label, False, False, 0)
        self._password = Gtk.Entry(visibility=False, input_purpose=Gtk.InputPurpose.PASSWORD)
        self._password.set_placeholder_text("Wi-Fi password")
        self._password.get_accessible().set_name("Wi-Fi password")
        self._password.connect("activate", self._submit_password)
        self._password.connect("changed", self._password_changed)
        self._prompt.pack_start(self._password, False, False, 0)
        actions = Gtk.Box(spacing=6, halign=Gtk.Align.END)
        cancel = Gtk.Button(label="Cancel")
        cancel.connect("clicked", self._cancel_password)
        actions.pack_start(cancel, False, False, 0)
        self._join = Gtk.Button(label="Connect")
        self._join.set_sensitive(False)
        self._join.connect("clicked", self._submit_password)
        actions.pack_start(self._join, False, False, 0)
        self._prompt.pack_start(actions, False, False, 0)
        self._prompt.show_all()
        self._prompt.set_no_show_all(True)
        self._prompt.hide()
        self.pack_start(self._prompt, False, False, 0)

        self._list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self._list.set_sort_func(
            lambda first, second, *_: (first.order > second.order) - (first.order < second.order)
        )
        self._list.connect("row-activated", self._select_network)
        self._empty = _label("No networks found.", "muted")
        self._empty.show()
        self._list.set_placeholder(self._empty)
        self._scroll = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
            max_content_height=225,
            propagate_natural_height=True,
        )
        self._scroll.add(self._list)
        self._scroll.show_all()
        self._available = Disclosure("Available networks", self._scroll)
        self._available.show_all()
        self._available.set_no_show_all(True)
        self._available.hide()
        self.pack_start(self._available, False, False, 0)
        self._switch.set_sensitive(False)
        self.connect("destroy", self._destroy)

    def set_active(self, active: bool):
        if self._active == active or self._destroyed:
            return
        self._active = active
        if active:
            if self._client is None and not self._starting:
                self._starting = True
                self._notice = ""
                NM.Client.new_async(self._lifetime, self._client_ready)
            self._timer = GLib.timeout_add_seconds(2, self._tick)
            self._refresh()
        else:
            GLib.source_remove(self._timer)
            self._timer = 0
            if self._refresh_source:
                GLib.source_remove(self._refresh_source)
                self._refresh_source = 0
            self._end_scan()
            self._scan_notice = ""
            self._close_password()

    def _destroy(self, _widget):
        self.set_active(False)
        self._destroyed = True
        self._lifetime.cancel()
        self._clear_attempt()
        for device, handlers in self._device_signals.items():
            for handler in handlers:
                GObject.signal_handler_disconnect(device, handler)
        self._device_signals.clear()
        if self._client is not None:
            for handler in self._client_signals:
                self._client.disconnect(handler)

    def _client_ready(self, _source, result, *_args):
        self._starting = False
        if self._destroyed:
            return
        try:
            self._client = NM.Client.new_finish(result)
        except GLib.Error:
            self._notice = "Couldn’t contact NetworkManager. Reopen this tab to retry."
        else:
            self._client_signals = [
                self._client.connect(signal, self._queue_refresh)
                for signal in (
                    "notify::nm-running", "notify::wireless-enabled",
                    "notify::wireless-hardware-enabled", "notify::networking-enabled",
                    "device-added", "device-removed", "connection-added", "connection-removed",
                )
            ]
        self._queue_refresh()

    def _queue_refresh(self, *_args):
        if self._active and not self._refresh_source:
            self._refresh_source = GLib.idle_add(self._refresh_idle)

    def _refresh_idle(self):
        self._refresh_source = 0
        self._refresh()
        return GLib.SOURCE_REMOVE

    def _tick(self):
        self._queue_refresh()
        return GLib.SOURCE_CONTINUE

    def _devices(self):
        devices = [device for device in self._client.get_devices() if isinstance(device, NM.DeviceWifi)]
        for device in self._device_signals.keys() - set(devices):
            for handler in self._device_signals.pop(device):
                GObject.signal_handler_disconnect(device, handler)
        for device in devices:
            if device not in self._device_signals:
                self._device_signals[device] = [
                    device.connect(signal, self._queue_refresh)
                    for signal in (
                        "notify::managed", "notify::state", "notify::active-connection",
                        "notify::active-access-point", "notify::last-scan",
                        "access-point-added", "access-point-removed",
                    )
                ]
        return [device for device in devices if device.get_managed()]

    def _refresh(self):
        client = self._client
        running = client is not None and client.get_nm_running()
        devices = self._devices() if client is not None else []
        enabled = running and client.wireless_get_enabled()
        unblocked = running and client.wireless_hardware_get_enabled()
        networking = running and client.get_property("networking-enabled")
        available = bool(devices and enabled and unblocked and networking)
        if self._attempt is not None and (not running or self._attempt.device not in devices):
            notice = "The Wi-Fi adapter was removed." if running else "NetworkManager stopped while connecting."
            self._activation_failed(self._attempt, notice)
        busy = self._attempt is not None or self._radio_pending is not None
        ready = [device for device in devices if device.get_state() in _SCAN_READY] if available else []

        with self._switch.handler_block(self._switch_handler):
            self._switch.set_active(enabled)
            self._switch.set_state(enabled)
        self._switch.set_sensitive(bool(devices and running and unblocked and networking and not busy))
        self._available.set_visible(available)
        if available:
            self._update_networks(devices, busy)
        else:
            self._end_scan()
            self._close_password()
        if self._password_target is not None:
            key, profile, key_mgmt = self._password_target
            network = self._networks.get(key)
            if network is None:
                self._close_password()
                self._notice = "That Wi-Fi network is no longer visible."
            elif network.connected:
                self._close_password()
            elif profile != network.profile or key_mgmt != _key_mgmt(network.ap, network.profile):
                self._close_password()
                self._notice = "The Wi-Fi connection changed. Select the network again."

        if self._scan_cancel is not None:
            self._update_scan(devices)
        self._empty.set_text("Looking for networks…" if self._scan_cancel is not None else "No networks found.")

        name, status = self._connection_status(devices) if available else ("", "")
        known = bool(running and devices)
        self._identity.set_visible(known)
        self._name.set_text(name or ("No network" if enabled else "Wi-Fi is off"))
        self._dot.set_connection(bool(name) if known else None)
        if self._starting:
            status = "Loading Wi-Fi…"
        elif not running:
            status = "NetworkManager is unavailable."
        elif not devices:
            status = "No Wi-Fi adapter managed by NetworkManager."
        elif not networking:
            status = "Networking is disabled in NetworkManager."
        elif not unblocked:
            status = "Wi-Fi is blocked by a hardware switch or airplane mode."
        elif self._radio_pending is not None:
            status = "Turning Wi-Fi on…" if self._radio_pending else "Turning Wi-Fi off…"
        elif enabled and not name and not ready and not status:
            status = "Wi-Fi adapter is not ready."
        self._status.set_text(status)
        self._status.set_visible(bool(status))
        notice = self._notice or self._scan_notice
        self._message.set_text(notice)
        self._message.set_visible(bool(notice))

        if ready and not busy and self._scan_cancel is None and GLib.get_monotonic_time() >= self._next_scan:
            self._start_scan(ready)

    def _connection_status(self, devices):
        connected = []
        connecting = []
        for device in devices:
            active = device.get_active_connection()
            if active is None:
                continue
            ap = device.get_active_access_point()
            raw = _ssid_bytes(ap) if ap is not None else b""
            name = _ssid_name(raw) if raw else active.get_id()
            if active.get_state() == NM.ActiveConnectionState.ACTIVATED:
                connected.append(name)
            elif active.get_state() == NM.ActiveConnectionState.ACTIVATING:
                connecting.append(name)
        if self._attempt is not None:
            name = _ssid_name(self._attempt.key[0])
            active = self._attempt.active
            waiting = (active is not None and self._attempt.device.get_active_connection() == active
                       and self._attempt.device.get_state() == NM.DeviceState.NEED_AUTH)
            status = f"Waiting for authentication on {name}…" if waiting else f"Connecting to {name}…"
        elif connecting:
            status = "Connecting to " + ", ".join(connecting) + "…"
        else:
            status = ""
        return ", ".join(connected), status

    def _update_networks(self, devices, busy):
        profiles = defaultdict(list)
        for profile in self._client.get_connections():
            wireless = profile.get_setting_wireless()
            if wireless is not None and wireless.get_ssid() is not None:
                profiles[wireless.get_ssid().get_data()].append(profile)
        for saved in profiles.values():
            saved.sort(key=lambda profile: profile.get_setting_connection().get_timestamp(), reverse=True)

        networks, ranks = {}, {}
        for device in devices:
            if device.get_state() < NM.DeviceState.DISCONNECTED:
                continue
            active = device.get_active_connection()
            in_use = active is not None and active.get_state() == NM.ActiveConnectionState.ACTIVATED
            active_ap = device.get_active_access_point() if in_use else None
            for ap in device.get_access_points():
                raw = _ssid_bytes(ap)
                if not raw or not any(raw):
                    continue
                key = raw, _security(ap)
                connected = ap == active_ap
                profile = active.get_connection() if connected else next((
                    profile for profile in profiles.get(raw, ())
                    if device.connection_valid(profile) and ap.connection_valid(profile)
                ), None)
                rank = (connected, profile is not None, in_use, ap.get_strength())
                if key not in ranks or rank > ranks[key]:
                    ranks[key] = rank
                    networks[key] = _Network(device, ap, profile, connected)
        self._networks = networks

        for key in self._rows.keys() - networks.keys():
            self._rows.pop(key).destroy()
        resort = False
        for key, network in networks.items():
            raw, security = key
            name = _ssid_name(raw)
            order = (not network.connected, network.profile is None, name.casefold(), key)
            row = self._rows.get(key)
            if row is None:
                row = Gtk.ListBoxRow()
                row.key = key
                row.order = order
                title = _label(name, "primary")
                title.set_ellipsize(Pango.EllipsizeMode.END)
                row.detail = _label(style="muted")
                row.detail.set_ellipsize(Pango.EllipsizeMode.END)
                row.signal = Gtk.Label()
                row.signal.get_style_context().add_class("panel-icon")
                row.signal.get_style_context().add_class("signal-icon")
                row.signal.get_style_context().add_class("muted")
                text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
                text.pack_start(title, False, False, 0)
                text.pack_start(row.detail, False, False, 0)
                content = Gtk.Box(spacing=8, margin_start=6, margin_end=6, margin_top=4, margin_bottom=4)
                content.pack_start(text, True, True, 0)
                content.pack_start(row.signal, False, False, 0)
                row.add(content)
                self._rows[key] = row
                self._list.add(row)
                row.show_all()
                row.set_no_show_all(True)
            elif row.order != order:
                row.order = order
                resort = True
            row.set_visible(not network.connected)
            row.detail.set_text("Saved" if network.profile is not None else _SECURITY_LABELS[security])
            strength = network.ap.get_strength()
            row.signal.set_text(_SIGNAL_ICONS[min((strength + 29) // 30, 3)])
            row.signal.get_accessible().set_name(f"Signal strength: {strength}%")
            row.set_activatable(not busy and not network.connected and (
                network.profile is not None or security in ("open", "personal")
            ))
        if resort:
            self._list.invalidate_sort()
        self._available.set_count(sum(not network.connected for network in networks.values()))

    def _set_radio(self, _switch, enabled):
        client = self._client
        self._radio_pending = enabled
        self._notice = self._scan_notice = ""
        self._close_password()
        self._end_scan()
        client.dbus_set_property(
            NM.DBUS_PATH, NM.DBUS_INTERFACE, "WirelessEnabled", GLib.Variant("b", enabled),
            15_000, self._lifetime, self._radio_finished,
        )
        self._refresh()
        return True

    def _radio_finished(self, client, result, *_args):
        if self._destroyed:
            return
        self._radio_pending = None
        try:
            client.dbus_set_property_finish(result)
        except GLib.Error as error:
            self._notice = ("Permission denied while changing Wi-Fi." if _denied(error)
                            else "NetworkManager couldn’t change Wi-Fi.")
        else:
            self._next_scan = 0
        self._queue_refresh()

    def _start_scan(self, devices):
        now = GLib.get_monotonic_time()
        self._next_scan = now + _SCAN_INTERVAL
        self._scan_deadline = now + _SCAN_TIMEOUT
        self._scan_completed = False
        self._scan_error = ""
        cancellable = self._scan_cancel = Gio.Cancellable()
        self._scan_waiting = {device: device.get_last_scan() for device in devices}
        for device in devices:
            device.request_scan_async(cancellable, self._scan_requested, cancellable)
        self._queue_refresh()

    def _scan_requested(self, device, result, cancellable):
        if cancellable != self._scan_cancel:
            return
        try:
            device.request_scan_finish(result)
        except GLib.Error as error:
            self._scan_waiting.pop(device, None)
            self._scan_error = ("Permission denied while scanning for Wi-Fi." if _denied(error)
                                else "Couldn’t scan for Wi-Fi. Retrying automatically.")
        self._queue_refresh()

    def _update_scan(self, devices):
        for device in tuple(self._scan_waiting):
            if device not in devices:
                del self._scan_waiting[device]
            elif device.get_last_scan() != self._scan_waiting[device]:
                self._scan_completed = True
                del self._scan_waiting[device]
        if not self._scan_waiting or GLib.get_monotonic_time() >= self._scan_deadline:
            if self._scan_completed:
                self._scan_notice = ""
            elif not self._networks:
                self._scan_notice = self._scan_error or "Wi-Fi scan timed out. Retrying automatically."
            self._end_scan()

    def _end_scan(self):
        if self._scan_cancel is not None:
            cancellable, self._scan_cancel = self._scan_cancel, None
            cancellable.cancel()
            self._scan_waiting.clear()

    def _select_network(self, _listbox, row):
        network = self._networks.get(row.key)
        if network is None or not row.get_activatable() or self._attempt is not None or self._radio_pending is not None:
            return
        self._notice = ""
        if (row.key[1] == "personal" and (network.profile is None or self._retry_key == row.key)
                and _key_mgmt(network.ap, network.profile) in _PERSONAL_KEY_MGMT):
            self._show_password(row.key, network)
            self._queue_refresh()
        else:
            self._connect_network(row.key, network)

    def _show_password(self, key, network):
        self._close_password()
        self._password_target = key, network.profile, _key_mgmt(network.ap, network.profile)
        name = _ssid_name(key[0])
        self._prompt_label.set_text(f"Password for {name}")
        self._join.set_label("Update password & connect" if network.profile is not None else "Connect")
        self._prompt.show()
        self._password.grab_focus()

    def _password_changed(self, entry):
        self._join.set_sensitive(entry.get_text_length() > 0)

    def _cancel_password(self, _button):
        self._close_password()
        self._notice = ""
        self._queue_refresh()

    def _close_password(self):
        self._password_target = None
        self._password.set_text("")
        self._prompt.hide()

    def _submit_password(self, _widget):
        if self._password_target is None:
            return
        key, profile, key_mgmt = self._password_target
        network = self._networks.get(key)
        if (network is None or network.connected or profile != network.profile
                or key_mgmt != _key_mgmt(network.ap, network.profile)):
            self._queue_refresh()
            return
        password = self._password.get_text()
        if not password:
            return
        if key_mgmt == "wpa-psk" and not NM.utils_wpa_psk_valid(password):
            self._notice = "Use a Wi-Fi password of 8–63 characters or a 64-digit hexadecimal key."
            self._queue_refresh()
            return
        self._connect_network(key, network, password, key_mgmt)

    def _connect_network(self, key, network, password=None, key_mgmt=None):
        profile = network.profile
        personal = key[1] == "personal" and _key_mgmt(network.ap, profile) in _PERSONAL_KEY_MGMT
        attempt = self._attempt = _Attempt(key, network.device, personal)
        self._retry_key = None
        self._notice = ""
        self._end_scan()
        self._close_password()
        self._queue_refresh()
        if profile is None:
            partial = NM.SimpleConnection.new()
            wireless = NM.SettingWireless.new()
            wireless.set_property("ssid", GLib.Bytes.new(key[0]))
            wireless.set_property("mode", NM.SETTING_WIRELESS_MODE_INFRA)
            partial.add_setting(wireless)
            if password is not None:
                security = NM.SettingWirelessSecurity.new()
                security.set_property("key-mgmt", key_mgmt)
                security.set_property("psk", password)
                partial.add_setting(security)
            self._client.add_and_activate_connection_async(
                partial, network.device, network.ap.get_path(), self._lifetime,
                self._activation_started, (attempt, True),
            )
        elif password is None:
            self._activate_saved(attempt, network)
        else:
            # Update only the selected profile, with a version check against concurrent edits.
            updated = NM.SimpleConnection.new_clone(profile)
            updated.get_setting_wireless_security().set_property("psk", password)
            args = GLib.Variant("a{sv}", {"version-id": GLib.Variant("t", profile.get_version_id())})
            flags = NM.ConnectionSerializationFlags
            profile.update2(
                updated.to_dbus(flags.WITH_NON_SECRET | flags.WITH_SECRETS),
                NM.SettingsUpdate2Flags.TO_DISK, args, self._lifetime,
                self._password_updated, (attempt, network),
            )

    def _password_updated(self, profile, result, context):
        attempt, network = context
        if self._attempt is not attempt:
            return
        try:
            profile.update2_finish(result)
        except GLib.Error as error:
            notice = ("Permission denied while updating the saved Wi-Fi password." if _denied(error)
                      else "Couldn’t update the saved Wi-Fi password. Select the network to retry.")
            self._activation_failed(attempt, notice, retry=True)
        else:
            self._activate_saved(attempt, network)

    def _activate_saved(self, attempt, network):
        self._client.activate_connection_async(
            network.profile, network.device, network.ap.get_path(), self._lifetime,
            self._activation_started, (attempt, False),
        )

    def _activation_started(self, client, result, context):
        attempt, new_profile = context
        if self._attempt is not attempt:
            return
        try:
            finish = client.add_and_activate_connection_finish if new_profile else client.activate_connection_finish
            attempt.active = finish(result)
        except GLib.Error as error:
            if _denied(error):
                notice = "Permission denied while connecting to Wi-Fi."
            elif error.matches(NM.DeviceError.quark(), NM.DeviceError.SPECIFICOBJECTNOTFOUND):
                notice = "That Wi-Fi network is no longer visible."
            else:
                notice = f"Couldn’t start a connection to {_ssid_name(attempt.key[0])}."
            self._activation_failed(attempt, notice)
        else:
            attempt.handler = attempt.active.connect("state-changed", self._activation_changed, attempt)
            self._activation_changed(attempt.active, attempt.active.get_state(), attempt.active.get_state_reason(), attempt)

    def _activation_changed(self, _active, state, reason, attempt):
        if state == NM.ActiveConnectionState.ACTIVATED:
            self._clear_attempt()
        elif state == NM.ActiveConnectionState.DEACTIVATED:
            # libnm may receive the device's detailed failure reason after this signal.
            GLib.idle_add(self._activation_ended, attempt, reason)
        self._queue_refresh()

    def _activation_ended(self, attempt, reason):
        if self._attempt is not attempt:
            return GLib.SOURCE_REMOVE
        active_reasons = NM.ActiveConnectionStateReason
        device_reasons = NM.DeviceStateReason
        device_reason = attempt.device.get_state_reason()
        auth = (reason in (active_reasons.NO_SECRETS, active_reasons.LOGIN_FAILED)
                or device_reason in (device_reasons.NO_SECRETS, device_reasons.SUPPLICANT_DISCONNECT,
                                     device_reasons.SUPPLICANT_TIMEOUT, device_reasons.SUPPLICANT_FAILED))
        name = _ssid_name(attempt.key[0])
        retry = False
        if auth:
            retry = attempt.personal
            notice = (
                f"Couldn’t authenticate with {name}. Select it to try another password." if attempt.personal
                else f"Authentication failed for {name}. Check its profile in system settings."
            )
        elif device_reason == device_reasons.SSID_NOT_FOUND:
            notice = f"{name} is no longer in range."
        elif reason == active_reasons.IP_CONFIG_INVALID:
            notice = f"Couldn’t obtain a network address from {name}."
        elif reason == active_reasons.CONNECT_TIMEOUT:
            notice = f"Connection to {name} timed out."
            retry = attempt.personal
        else:
            notice = f"Couldn’t connect to {name}."
            retry = attempt.personal and reason in (
                active_reasons.DEVICE_DISCONNECTED, active_reasons.UNKNOWN, active_reasons.NONE,
            )
        if retry and not auth:
            notice += " Select it to try another password."
        self._activation_failed(attempt, notice, retry=retry)
        return GLib.SOURCE_REMOVE

    def _activation_failed(self, attempt, notice, retry=False):
        self._clear_attempt()
        self._notice = notice
        if retry:
            self._retry_key = attempt.key
        self._queue_refresh()

    def _clear_attempt(self):
        attempt, self._attempt = self._attempt, None
        if attempt is not None and attempt.handler:
            attempt.active.disconnect(attempt.handler)
