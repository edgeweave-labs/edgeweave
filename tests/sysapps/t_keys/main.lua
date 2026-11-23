local weave = require "weave"
local keys = weave.need("keys")
local labels = {}
for _, k in ipairs(keys) do
  labels[#labels + 1] = k.spec.label
  k:on("event", function(e) weave.log("key " .. k.spec.label .. " " .. e) end)
end
table.sort(labels)
weave.log("labels " .. table.concat(labels, ","))
