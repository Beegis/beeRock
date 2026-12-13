def classFactory(iface):
    from .plugin import BeeRockPlugin
    return BeeRockPlugin(iface)
