"""Qt widgets for the main window, captions, transcripts and related tools.

`main` connects the widgets to the shared state in `ui` (decision 0032).
Each window owns its stylesheet. Widgets render plain Python `views` and
pass actions back to them. Domain rules live in `core`.
"""
