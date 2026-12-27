# The stefeli build of ContiTool: read this first

`stefeli` is our own branch: upstream ContiTool plus all our features. We build from it.

- Upstream: https://github.com/perkthefox/mqb_contitool (git remote `upstream`)
- Our fork: https://github.com/magna413/mqb_contitool (git remote `fork`)
- What we have on top of upstream: `CHANGELOG.stefeli.md`
- Project layout and engineering rules: `AGENTS.md` (upstream's file, still applies)

Push only to `fork`. (Until 2026-12-27 the upstream remote was called `origin` here.)

## Branches

| Branch | Purpose |
|---|---|
| `upstream/candidate/2.3.0` | Upstream's development branch. We never commit to it. |
| `feat/*`, `fix/*` | One branch per feature, based on upstream, so it can be sent as a PR. |
| `stefeli` | Upstream plus everything of ours. Never open a PR from it. |

## Add a feature

Several sessions can work at once if each uses its own worktree. Leave this folder on `stefeli`.

If upstream might want it, base it on upstream:

    git fetch upstream --tags
    git worktree add -b feat/<name> ../mqb_contitool_<name> upstream/candidate/2.3.0
    # work, test and commit there, then in this folder:
    git merge --no-ff feat/<name>

If it is only for us, or needs one of our unmerged features, base it on `stefeli` instead of
`upstream/candidate/2.3.0`.

Then add a line to `CHANGELOG.stefeli.md`. Do not edit `CHANGELOG.md`; it is upstream's file and
our edits there conflict on every import.

## Import a new upstream release

    git fetch upstream --tags
    git switch stefeli
    git merge v2.3.0-rcNN

Merge, do not rebase. Expected conflicts:

- Version in `src/contitool/__init__.py` and `pyproject.toml`: set `2.3.0-rcNN+stefeli.1` and `2.3.0rcNN+stefeli.1`.
- A feature of ours that upstream accepted in changed form: take upstream's version, drop ours, and move its
  entry in `CHANGELOG.stefeli.md` to "Accepted upstream".
- `src/contitool/updates.py`: keep our repository address and the `+stefeli.N` version support.

For a new build on the same upstream version, only raise `N` in `+stefeli.N`.

## Test and build

The worktree has its own Python environment in `.venv`.

    QT_QPA_PLATFORM=offscreen .venv/Scripts/python.exe -m pytest -q -n 4 --dist worksteal
    .venv/Scripts/python.exe scripts/build_release.py

The program ends up in `dist/ContiTool/`, the zip in `dist/release/`.

### Known failures

On our Windows PC 15 tests fail on both plain upstream `v2.3.0-rc59` and `stefeli`, and still on rc60 (1962 pass). They are
mostly GUI layout checks. Only failures outside this list are ours to fix:

- `tests/test_ars4b_gui.py::test_ars4b_screen_x_vs_non_x_banners_vfbl_reading_and_auto_x_odx_unlock`
- `tests/test_bugfix_can.py::test_a_cancel_held_back_by_the_uflash_write_leaves_the_write_on_record`
- `tests/test_connection_dialog.py::test_dialog_keeps_its_size_and_never_scrolls_sideways`
- `tests/test_dpdu.py::test_a_driver_copied_next_to_contitool_is_offered_first_and_only_64_bit`
- `tests/test_fpke.py::test_gui_opens_dedicated_kombi_screen_for_fpke_uds_and_dumps`
- `tests/test_gui_languages.py::test_all_shipped_languages_are_selectable_without_losing_the_workspace`
- `tests/test_gui_languages.py::test_narrow_picker_can_wrap_a_long_community_label`
- `tests/test_gui_languages.py::test_translation_files_menu_and_non_destructive_cancel`
- `tests/test_gui_reskin.py::test_narrow_picker_and_terminal_have_reachable_actions[en]`
- `tests/test_gui_reskin.py::test_narrow_picker_and_terminal_have_reachable_actions[ru]`
- `tests/test_gui_reskin.py::test_radar_long_selection_fits_in_one_or_two_lines`
- `tests/test_gui_reskin.py::test_return_to_open_document_preserves_page_and_collapsible_metadata`
- `tests/test_mrr_rsa_vnci_pinout.py::test_mrr_t8_pinout_card_and_guide_dialog_auto_selection`
- `tests/test_rc27_status.py::test_cluster_status_in_bus_dialog_and_workspace[False]`
- `tests/test_rc27_status.py::test_cluster_status_in_bus_dialog_and_workspace[True]`

## License

Free of charge only. Whoever gets a build from us must also get the source of our changes, under the same
license, with the `Required Notice:` lines intact.
