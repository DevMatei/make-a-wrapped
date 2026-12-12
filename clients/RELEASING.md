# releasing the clients

both packages publish from github actions (`.github/workflows/publish-clients.yml`) with trusted publishing, so no tokens live in the repo.

## once

* **pypi:** on pypi.org, account settings, publishing, add a pending publisher: project `make-a-wrapped`, owner `DevMatei`, repo `make-a-wrapped`, workflow `publish-clients.yml`, environment `pypi`
* **npm:** trusted publishing is set per package, so the package has to exist first. publish 1.0.0 by hand once (`cd clients/js && npm login && npm publish --access public`), then on npmjs.com open the package, settings, trusted publisher, github actions: owner `DevMatei`, repo `make-a-wrapped`, workflow `publish-clients.yml`, environment `npm`. after that, turn on "require two-factor and disallow tokens"
* **github:** settings, environments, create `npm` and `pypi`. optionally only allow tags matching `js-v*` and `py-v*` to deploy to them

## every release

1. bump the version: `clients/js/package.json`, or both `clients/python/pyproject.toml` and `__version__` in `clients/python/src/make_a_wrapped/__init__.py`
2. commit it
3. tag and push: `git tag js-v1.0.1 && git push origin js-v1.0.1` (or `py-v1.0.1`)

the workflow refuses to publish if the tag and the version don't match, and runs the tests first.
