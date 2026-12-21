"""App control: Harbor presses, types and picks menu items in the app in front.

The person asks ("click Export", "type my address in the search field") and Harbor
reads the front window's accessibility tree, decides one small action at a time,
and the app performs it. Nothing here looks at pixels, and nothing read from the
screen leaves this Mac: planning runs on the local model only.

Layout:

- ``contract``  the types and interfaces every other module is written against.
- ``observe``   a window as short numbered lines for the model, and what changed.
- ``actions``   the action lines the model may write, their grammar and parser.
- ``direct``    requests that name their target outright need no model at all.
- ``risk``      what is never touched, what needs a card, what may just run.
- ``loop``      one task: observe, decide, check, act, until done or stopped.
- ``host``      the binding to Harbor: the app, the model, cards, settings.

See docs/plans/2026-12-18-app-control.md.
"""
