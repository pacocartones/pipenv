``pipenv uninstall <package>`` no longer removes a package from the lock file that the locked version of another package still needs.
This happened when a newer version of that other package no longer needed it.
