from screens.data_bundle import DataBundleScreen


def test_user_data_catalog_loads_live_idata_prices_not_static_samples():
    class ScreenHarness:
        show_agent_pricing = False
        catalog_provider = "idata"
        catalog_hint = ""
        bundle_helper_text = ""
        _catalog_items = None
        rendered = None
        loaded = False
        _catalog_key = staticmethod(DataBundleScreen._catalog_key)

        def _render_catalog(self, items):
            self.rendered = items

        def load_catalog(self):
            self.loaded = True

    screen = ScreenHarness()
    DataBundleScreen._auto_load_catalog(screen, "MTN")

    assert screen.loaded is True
    assert screen.rendered == []
    assert screen._catalog_items == []
    assert "live iData" in screen.catalog_hint
