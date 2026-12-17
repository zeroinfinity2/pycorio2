# Publishing pycorio2

Run `python -m build` to prepare a source distribution and wheel locally.

## Run a tagged release

PyPI publication requires the repository owner's explicit approval. In
GitHub Actions, run **Publish tagged release to PyPI** from `main` and enter
the tag, such as `v0.4.0a1`. The tag must point to a commit on `main` and
match the version in that commit's `pyproject.toml`.

The default run builds, checks, and tests the tagged package and saves the
wheel and source distribution for review. Select **Upload to production
PyPI** when starting an approved publish run. To retry a partial upload,
rerun the failed publish job so it can reuse the original build. The job
checks the hashes of files already on PyPI before sending the remaining files.

## One-time Trusted Publishing setup

Before the first publish with this workflow, create the GitHub Actions
environment `pypi` and restrict deployments to the `main` branch. In the
`pycorio2` project on PyPI, add a GitHub Trusted Publisher with owner
`zeroinfinity2`, repository `pycorio2`, workflow filename
`publish-pypi.yml`, and environment `pypi`. [PyPI Trusted Publishing setup](https://docs.pypi.org/trusted-publishers/adding-a-publisher/)
