"""Voice on Linux: hearing, speaking, reading pictures and recording meetings.

The service does all of it, so closing the window never stops a recording and the
window never opens an audio device. Models run in a separate worker process, loaded
when first used and ended when idle; audio is never written to disk and never logged.
"""
