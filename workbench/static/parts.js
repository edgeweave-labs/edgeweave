/* The places of the page that a plugin's script can fill (workbench/part.py). Nothing is in them by itself.

     screens.head    () -> element             a button above the devices' screens
     add.mode        {key, icon, form(page), check(page), onData(page, kind)}    one more way to connect in "Add a device"; `check` is the hint of step 3
     device.screen   (view) -> void            a screen picture was made: {img, frame, node (now shown), base, width, height}
     device.controls (base) -> {el, shown(node), update(node)}    what stands under a device's screen; `shown`: it has something for this device
     device.remove   (node) -> element or null       how to remove this device, when "My devices" has no answer
     app.run         (app, panel) -> {el, reload(), names()}    one more section of "Where it runs"; names: devices whose screens belong to the page

   Parts.add(place, thing) registers; the page asks Parts.all(place). */
(() => {
'use strict';
const places = new Map();
window.Parts = {
  add(place, thing) { places.set(place, [...(places.get(place) || []), thing]); },
  all(place) { return places.get(place) || []; },
};
})();
