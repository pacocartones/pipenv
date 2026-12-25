Restore the Pipfile and lockfiles when ``pipenv upgrade <package>`` or ``pipenv update <package>`` fails
before every lockfile is written, for example when no version matches.
The new version was already in the Pipfile but not in ``Pipfile.lock``,
so the next ``pipenv install --deploy`` failed.
Without ``--lock-only``, a Pipfile that the failed command created is removed.
