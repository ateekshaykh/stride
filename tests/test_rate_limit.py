from rate_limit import RateLimiter


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def make():
    clock = Clock()
    return RateLimiter(clock=clock), clock


def test_allows_up_to_the_limit_then_blocks():
    limiter, _ = make()
    assert all(limiter.hit('k', 3, 3600) is None for _ in range(3))
    retry = limiter.hit('k', 3, 3600)
    assert retry is not None and 1 <= retry <= 3601


def test_blocked_request_is_not_counted():
    limiter, clock = make()
    for _ in range(3):
        limiter.hit('k', 3, 3600)
    assert limiter.hit('k', 3, 3600) is not None
    clock.now = 3601  # only the 3 real hits needed to expire
    assert all(limiter.hit('k', 3, 3600) is None for _ in range(3))


def test_keys_are_independent():
    limiter, _ = make()
    for _ in range(3):
        limiter.hit('a', 3, 3600)
    assert limiter.hit('a', 3, 3600) is not None
    assert limiter.hit('b', 3, 3600) is None


def test_budget_returns_after_the_window():
    limiter, clock = make()
    for _ in range(2):
        limiter.hit('k', 2, 100)
    assert limiter.hit('k', 2, 100) is not None
    clock.now = 100
    assert limiter.hit('k', 2, 100) is None


def test_window_slides_instead_of_resetting():
    limiter, clock = make()
    limiter.hit('k', 2, 100)           # t=0
    clock.now = 60
    limiter.hit('k', 2, 100)           # t=60
    clock.now = 101                    # the t=0 hit has expired, the t=60 one has not
    assert limiter.hit('k', 2, 100) is None
    assert limiter.hit('k', 2, 100) is not None


def test_retry_after_points_at_when_budget_frees_up():
    limiter, clock = make()
    limiter.hit('k', 2, 100)           # t=0
    clock.now = 40
    limiter.hit('k', 2, 100)           # t=40
    clock.now = 50
    retry = limiter.hit('k', 2, 100)   # needs the t=0 hit to expire, 50s from now
    assert 50 <= retry <= 52


def test_weighted_cost():
    limiter, _ = make()
    assert limiter.hit('k', 4, 3600, cost=3) is None
    assert limiter.hit('k', 4, 3600, cost=2) is not None
    assert limiter.hit('k', 4, 3600, cost=1) is None


def test_cost_larger_than_limit_can_never_fit():
    limiter, _ = make()
    assert limiter.hit('k', 3, 3600, cost=4) == 3600


def test_non_positive_limit_disables_the_check():
    limiter, _ = make()
    assert all(limiter.hit('k', 0, 3600) is None for _ in range(100))
    assert limiter.hit('k', -1, 3600) is None


def test_idle_keys_are_pruned_when_many_accumulate():
    limiter, clock = make()
    for i in range(10001):
        limiter.hit(f'ip{i}', 5, 10)
    clock.now = 1000
    limiter.hit('fresh', 5, 10)
    assert len(limiter._hits) < 10001
