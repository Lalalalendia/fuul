# M08E — advertising, statistics and tasks layout

Candidate; CI and visual acceptance pending. #124 passed five workflows after architecture/WAL fixes. Browser probe #125 is independent and not included.

Advertising: account/project-scoped read-only snapshot of saved book settings, original pool eligibility rule, chapter mappings, actual advertised-in project usage, pending updates, and usage chapter IDs. Foreign-account mappings are excluded even if malformed historical data exists. The original widget positions and control labels are retained; all remote and write actions remain disabled.

Statistics: original SQLite daily/history, 7/30-day income, lifetime income, traffic, purchase/subscription, API usage and trailing delayed-publication aggregates. Cumulative bookmarks use the original bounded 20000-day history and ascending positive increments. Native Qt contains original summary groups and daily/bookmarks tabs, a dependency-free chart and lazy table models. An independent one-shot Rust reader runs when either metrics tab is first opened; local refresh reloads both views, and does not cancel source selection requests. No credentials, chapter bodies, ad HTML, network or production writes.

Tasks: original idle layout and filters are represented, but a visible disconnected state replaces the misleading empty live queue. There is no live task executor, task delta routing, filtering of real tasks, network state or cancellation acceptance in this package.

The shared fixture populates two real ad mappings, one pending update, four daily rows, a foreign-account sentinel, API usage and publication status. CI compares the actual original Python persistence APIs with Rust, includes ownership rejection and durable file hashes, exercises GUI tabs, local refresh and screenshots on Windows/Linux, and adds a populated Python Windows reference with cumulative bookmark view. No new dependencies, original Python changes, or baseline waiver. Remaining three card tabs plus actual actions/live queue, complete external TOC, editors and full screenshot acceptance are not complete.
