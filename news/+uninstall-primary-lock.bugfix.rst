``pipenv uninstall <package>`` no longer creates an empty lock file that looks up to date, and neither does ``pipenv uninstall --all``.
With a ``Pipfile.lock`` it does not replace the pins with those of another tool's ``pylock.toml``.
When the Pipfile has changes that are not locked yet, or the lock file has no Pipfile hash, the lock file is not marked as up to date and a warning says so.
If the only lock file is an unreadable ``pylock.toml``, it is reported and left as it is.
