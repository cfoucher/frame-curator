## Summary
<!-- What does this change and why? -->

## Checklist
See [Contributing](https://github.com/cfoucher/frame-curator/blob/main/CONTRIBUTING.md) for test environments and the coverage gate.

- [ ] Ruff: `ruff check custom_components tests`
- [ ] Card (node --test): `node --test "tests/js/*.test.mjs"`
- [ ] Pytest (minimum supported HA): `requirements_test_minimum.lock`
- [ ] Pytest (latest stable HA): `requirements_test.lock`
- [ ] hassfest and HACS checks pass
- [ ] Bumped `manifest.json` version if the change requires it
- [ ] Tested against a real Frame TV (if it touches the TV API)
- [ ] Commit messages contain no AI-tool co-author trailers or AI session links
