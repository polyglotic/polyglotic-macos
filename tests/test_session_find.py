"""Find in a session as one model U13 can bind (rows 27 and 101, 2021)."""

from polyglotic_desktop.core.listening.session_find import FindLine, SessionFind


def test_find_counts_lines_and_steps_in_order_and_wraps() -> None:
    find = SessionFind(
        [
            FindLine(10, "casa", "casa"),
            FindLine(11, "la casa", "la casa"),
            FindLine(12, "perro", "perro"),
            FindLine(13, "casas", "casas"),
        ]
    )

    find.search("casa")
    assert (find.matches, find.count, find.current) == ((10, 11, 13), 3, 10)
    assert [find.next(), find.next(), find.next()] == [11, 13, 10]

    find.search("")
    assert (find.matches, find.count, find.current) == ((), 0, None)
    assert find.next() is None


def test_the_misheard_word_finds_a_fixed_line_and_says_as_heard() -> None:
    lines = [
        FindLine(1, "otra frase", "otra frase"),
        FindLine(2, "la cassa", "la casa"),
    ]
    find = SessionFind(lines)

    find.search("CASSA")
    assert (find.matches, find.current, find.as_heard) == ((2,), 2, True)

    find.search("Casa")
    assert (find.matches, find.current, find.as_heard) == ((2,), 2, False)
