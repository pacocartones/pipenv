Restore the Pipfile and lockfiles when ``pipenv uninstall <package>`` fails before the new lock is written,
for example when the remaining packages cannot be resolved.
The package was already gone from the Pipfile but still in ``Pipfile.lock``,
so the next ``pipenv install --deploy`` failed.
