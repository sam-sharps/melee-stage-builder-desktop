These stage JSON files are test fixtures copied from `stage-editor/stages`.

Tests should read from this directory when they need stable authored stage data.
The editable examples in `stage-editor/stages` may be changed, deleted, or made
more playable without silently changing unit-test expectations.

The `components/` fixtures exercise cross-stage component composition. They are
test inputs, not user-facing stage-library entries. Runtime proof scenarios may
refer to generated bundles under `.runtime/artifacts`, but their authored stage
contract must live here.
