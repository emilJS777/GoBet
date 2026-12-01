class RetryAfterError(Exception):
    def __init__(self, retry_after: int):
        super().__init__(f"Retry after {retry_after} seconds")
        self.retry_after = max(1, retry_after)
