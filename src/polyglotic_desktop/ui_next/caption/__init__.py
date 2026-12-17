"""Painting, controls and pointer state for `ui_next.caption_window`.

Each caption window keeps its own canvas and scroll position, even as a
column in a joined window. The host handles placement and fading. Hit
testing uses the painted glyphs. Hovering over words holds the view steady
for a click while captions continue to arrive.

Showing captions leaves the foreground app active. A left click can focus
the caption window for shortcuts. Right-clicking a selection copies it
directly, while right-clicking a caption opens its menu. Keep caption text
out of logs.
"""
