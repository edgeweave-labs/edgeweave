# Write an app (device)

An app that runs on the device itself is a small Lua program. It draws on the
device's screen, reads touch and keys, and uses the device's OS API: status
bar, soft keys, network, storage, settings, notifications, widgets.

Apps for the Hub (`weave hub`, shown on every screen) are a different kind:
see [write-a-hub-app.md](write-a-hub-app.md). The device-app API below is
described in full in [app-api.md](../reference/app-api.md).

## What an app is

```text
brief/
  app.toml   # the manifest: id, name, version, which contract it needs
  main.lua   # the program
  icon.png   # 48 x 48, black and white, for the launcher
```

`app.toml`:

```toml
id = "brief"
name = "簡報"
mark = "簡"
version = "1.0.0"
requires_contract = 5

[needs.screen]
kind = "display.scene"
count = "one"

[needs.text]
kind = "raster.text"
count = "one"

[needs.net]
kind = "net.http"
count = "one"
```

System apps ship with the device's firmware; apps from the SD card or internal
storage and apps installed from the Hub use the same loader and the same API.
There is no private API for system apps.

## The UI kit

Drawing goes through `weave.ui`: ask for the screen and the text renderer,
draw elements, then show the page.

```lua
local ui = weave.ui.new(weave.need("screen"), weave.need("text"))
```

Nothing reaches the screen until `ui:flush()`; `ui:take()` returns the
elements without showing them (for widget snapshots). The kit also carries
hit testing (`ui:tap`, `ui:hit`, `ui:on_touch`: taps, long press and swipes
in one place) and the on-screen keyboard. Details are in
[UI kit (`weave.ui`)](../reference/app-api.md#ui-kit-weaveui).

Don't draw outside the rectangle you were given: the picture changes shape
between the Hub (which renders your app for the store preview) and the
device.

## Capabilities and `needs`

A device is a set of capabilities (screen, touch, network, store, ...); an app
declares the ones it cannot run without in `needs`, and takes each one with
`weave.need`:

```lua
local http = weave.need("net")    -- kind "net.http"; fails fast when the device has none
```

The store refuses to install an app on a device that lacks a needed
capability. The full capability list is in
[Capabilities on the device](../reference/app-api.md#capabilities-on-the-device);
Hub-side capabilities (photo library, home assistant, host actions) are in
[Capabilities from the Hub](../reference/app-api.md#capabilities-from-the-hub).

## Storage, settings, notifications

The store keeps settings across reboots ([`weave.store`](../reference/app-api.md#store-weavestore));
notifications leave the app and show a system card, and tapping the card
comes back ([`sys.notify`](../reference/app-api.md#sysnotify)).
A `notify` call without the permission answers `denied`: the user grants each
group once and can take it back in the device's Settings
([Permissions](../reference/app-api.md#permissions)).

## Running and testing

```sh
bin/weave app new brief     # a workspace folder with app.toml, main.lua, tests/
bin/weave app test brief    # the app's own tests
```

`weave app test` is the app's own tests in its folder (the path form,
`bin/weave app test <folder>`, works too). The platform's test suite
(`make test`) covers the API itself. Before flashing to a device, read the
screen back: `bin/weave shot <device> -o out/room.png` writes the device's
framebuffer to a PNG — open it and look: nothing clipped, nothing
overlapping, colours only from that screen's palette.
