# gd-kit

Release and repository tooling for more than one repository. Standard library only, Python 3.11 or later, no runtime dependency.

Install it by pinning a release tag of the repository that holds it, with the package's subdirectory named:

```sh
pip install "gd-kit @ git+https://github.com/<owner>/<repository>@<tag>#subdirectory=packages/gd-kit"
```

Every module, what each one is for, how this repository consumes the package and how another repository adopts it is in [docs/gd-kit.md](../../docs/gd-kit.md).
