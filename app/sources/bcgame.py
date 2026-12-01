from .roobet import RoobetSource


class BCGameSource(RoobetSource):
    def __init__(self, settings, transport=None, raw_repository=None):
        super().__init__(
            settings, transport=transport, raw_repository=raw_repository,
            api_base="https://api-k-c7818b61-623.sptpub.com/api",
            source_name="bc-game", bookmaker="BC.Game",
        )
        self.brand_id = settings.bcgame_brand_id
        self.feed_id = settings.bcgame_feed_id
        self.max_events = settings.bcgame_max_events
        self.poll_interval = max(1, settings.bcgame_poll_interval_seconds)
        self.stream_autostart = settings.bcgame_stream_enabled
