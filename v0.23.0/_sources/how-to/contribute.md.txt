```{include} ../../.github/CONTRIBUTING.md
```

## Changelog and releases

A pull request that users would notice adds a line to `CHANGELOG.md` under `## Unreleased`, in the `### Breaking changes`, `### Added`, `### Changed` or `### Fixed` subsection that fits. To release, a pull request renames `## Unreleased` to `## [X.Y.Z] - date` and adds a new empty `## Unreleased` above it. Then make the GitHub release for tag `vX.Y.Z`, and CI puts that CHANGELOG section at the top of the release notes, followed by the generated list of pull requests. Whatever notes you wrote or generated in the GitHub UI are replaced, so there is no need to fill them in. A prerelease tag such as `vX.Y.Za1` uses the `## Unreleased` section instead. The release fails if the section is missing or empty. This is a stop-gap until [python-copier-template PR 373](https://github.com/DiamondLightSource/python-copier-template/pull/373) replaces it.
