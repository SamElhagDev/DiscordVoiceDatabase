"""RTP sequence arithmetic and the per-user reorder buffer."""

import pytest

from recording.recorder import JITTER_DEPTH, _JitterBuffer, _seq_delta


class TestSeqDelta:
    def test_forward_and_backward(self):
        assert _seq_delta(0, 1) == 1
        assert _seq_delta(1, 0) == -1
        assert _seq_delta(100, 100) == 0

    def test_wraparound_is_a_small_step_not_a_huge_one(self):
        # 65535 -> 0 is the next packet, not 65535 packets backwards.
        assert _seq_delta(65535, 0) == 1
        assert _seq_delta(0, 65535) == -1

    def test_half_space_boundary(self):
        # Exactly half the sequence space reads as maximally behind.
        assert _seq_delta(0, 0x8000) == -32768
        assert _seq_delta(0, 0x7FFF) == 32767


class TestJitterBuffer:
    def test_holds_packets_until_depth_is_reached(self):
        buf = _JitterBuffer(depth=12)
        for seq in range(100, 112):  # 12 packets: 100..111
            assert buf.push(seq, f"p{seq}".encode()) == []

        # The 13th push pulls the oldest packet out in order.
        assert buf.push(112, b"p112") == [(100, b"p100")]

    def test_late_packet_is_reordered_not_reported_lost(self):
        buf = _JitterBuffer(depth=12)
        buf.push(100, b"p100")
        buf.push(102, b"p102")
        buf.push(101, b"p101")  # arrives out of order, still inside the window
        for seq in range(103, 112):
            buf.push(seq, f"p{seq}".encode())

        assert buf.push(112, b"p112") == [(100, b"p100")]
        # 101 comes back as real audio, not a gap.
        assert buf.push(113, b"p113") == [(101, b"p101")]

    def test_never_arriving_packet_is_reported_as_a_gap(self):
        buf = _JitterBuffer(depth=12)
        buf.push(100, b"p100")
        for seq in range(102, 113):  # 101 never arrives
            buf.push(seq, f"p{seq}".encode())

        assert buf.push(113, b"p113") == [(101, None)]

    def test_packet_older_than_the_window_is_dropped(self):
        buf = _JitterBuffer(depth=12)
        for seq in range(100, 113):
            buf.push(seq, f"p{seq}".encode())
        # base has advanced past 100; a straggler for it is discarded.
        assert buf.push(100, b"late") == []

    def test_large_forward_jump_resets_the_buffer(self):
        buf = _JitterBuffer(depth=12)
        buf.push(100, b"p100")
        buf.push(105, b"p105")
        # >500 ahead: treat as a new stream rather than 500 lost packets.
        assert buf.push(2000, b"new") == []
        assert buf.drain() == [(2000, b"new")]

    def test_drain_flushes_everything_in_order(self):
        buf = _JitterBuffer(depth=12)
        buf.push(100, b"p100")  # first push fixes the window's base
        for seq in (103, 102, 101):
            buf.push(seq, f"p{seq}".encode())

        assert buf.drain() == [
            (100, b"p100"),
            (101, b"p101"),
            (102, b"p102"),
            (103, b"p103"),
        ]

    def test_first_push_fixes_the_base_and_earlier_packets_are_dropped(self):
        # The window can't reorder from before it opened.
        buf = _JitterBuffer(depth=12)
        buf.push(103, b"p103")
        assert buf.push(100, b"p100") == []
        assert buf.push(102, b"p102") == []

        assert buf.drain() == [(103, b"p103")]

    def test_drain_resets_state(self):
        buf = _JitterBuffer(depth=12)
        buf.push(100, b"p100")
        buf.drain()
        assert buf.drain() == []
        # A fresh base is adopted after the reset.
        assert buf.push(500, b"p500") == []

    def test_ordering_survives_sequence_wraparound(self):
        buf = _JitterBuffer(depth=4)
        for seq in (65534, 65535, 0, 1):
            buf.push(seq, f"p{seq}".encode())

        assert buf.drain() == [
            (65534, b"p65534"),
            (65535, b"p65535"),
            (0, b"p0"),
            (1, b"p1"),
        ]

    def test_default_depth_matches_module_constant(self):
        buf = _JitterBuffer()
        for seq in range(JITTER_DEPTH):
            assert buf.push(seq, b"x") == []
        assert buf.push(JITTER_DEPTH, b"x") == [(0, b"x")]


@pytest.mark.parametrize("depth", [1, 4, 12, 32])
def test_drain_returns_every_pushed_packet(depth):
    buf = _JitterBuffer(depth=depth)
    emitted = []
    for seq in range(200, 260):
        emitted.extend(buf.push(seq, f"p{seq}".encode()))
    emitted.extend(buf.drain())

    assert [seq for seq, _ in emitted] == list(range(200, 260))
    assert all(payload is not None for _, payload in emitted)
