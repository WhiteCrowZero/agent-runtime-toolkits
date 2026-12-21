"""Native protocols. Imports on the controller must remain stdlib-only."""

from . import alfworld, assetops, simuhome, tau2

REGISTRY = {
    "simuhome": simuhome,
    "tau2-bench": tau2,
    "alfworld-visual": alfworld,
    "assetopsbench": assetops,
}
