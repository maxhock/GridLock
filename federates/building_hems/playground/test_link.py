from link import Link

HOUR = 3600


def test_nothing_to_read_before_the_first_send() -> None:
    assert Link(HOUR).read(0) is None


def test_same_step_link_shows_the_value_sent_in_this_step() -> None:
    link: Link[str] = Link(HOUR, delay=0)

    link.send(0, "a")

    assert link.read(0) == "a"


def test_delayed_link_shows_the_step_before() -> None:
    link: Link[str] = Link(HOUR, delay=1)
    link.send(0, "a")

    assert link.read(0) is None
    assert link.read(HOUR) == "a"

    link.send(HOUR, "b")

    assert link.read(HOUR) == "a"
    assert link.read(2 * HOUR) == "b"


def test_a_later_send_in_the_same_step_replaces_the_earlier_one() -> None:
    link: Link[str] = Link(HOUR)
    link.send(0, "a")
    link.send(0, "b")

    assert link.read(0) == "b"
