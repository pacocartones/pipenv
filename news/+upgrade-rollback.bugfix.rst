Restore the Pipfile and lockfiles when ``pipenv upgrade <package>`` or ``pipenv update <package>`` fails
before every lockfile is written, for example when no version matches.
The new version was already in the Pipfile but not in ``Pipfile.lock``,
so the next ``pipenv install --deploy`` failed.
A Pipfile that the failed command created is removed.
With ``--lock-only`` and no ``--index`` nothing is restored, because the Pipfile gets no new entry.
