-- Scoped strictly to the internal Cirrus Logic CS4208 controller (0000:00:1b.0)
-- so HDMI, USB, and Bluetooth endpoints keep their default buffering/suspend behavior.
rule = {
  matches = {
    {
      { "node.name", "matches", "alsa_input.pci-0000_00_1b.0.*" },
    },
    {
      { "node.name", "matches", "alsa_output.pci-0000_00_1b.0.*" },
    },
  },
  apply_properties = {
    ["api.alsa.headroom"] = 1024,
    ["api.alsa.period-size"] = 1024,
    ["session.suspend-timeout-seconds"] = 0,
  },
}

table.insert(alsa_monitor.rules, rule)
