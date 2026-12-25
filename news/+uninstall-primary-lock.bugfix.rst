``pipenv uninstall <package>`` no longer leaves a lock file that looks up to date but lacks packages.
Without a lock file it does not create an empty one, and neither does ``pipenv uninstall --all``.
With a ``Pipfile.lock`` it does not replace the pins with those of an unrelated ``pylock.toml``.
When the Pipfile has changes that are not locked yet, the lock file stays out of date and a warning says so.
If the only lock file is an unreadable ``pylock.toml``, it is reported and left as it is.
