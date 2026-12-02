from commander.navigation_history import NavigationHistory


def test_history_limit_and_duplicate_visit(tmp_path):
    paths = [tmp_path / str(i) for i in range(52)]
    for path in paths:
        path.mkdir()
    history = NavigationHistory(str(paths[0]))
    for path in paths[1:]:
        history.record(str(path))
    history.record(str(paths[-1]))

    visited = []
    while (path := history.move(-1)) is not None:
        visited.append(path)
    assert visited == [str(path) for path in reversed(paths[2:-1])]
    assert history.move(1) == str(paths[3])


def test_history_skips_missing_folders_and_discards_forward_branch(tmp_path):
    paths = [tmp_path / str(i) for i in range(4)]
    for path in paths:
        path.mkdir()
    history = NavigationHistory(str(paths[0]))
    for path in paths[1:3]:
        history.record(str(path))
    paths[1].rmdir()

    assert history.move(-1) == str(paths[0])
    assert history.move(1) == str(paths[2])
    assert history.move(-1) == str(paths[0])
    history.record(str(paths[3]))
    assert history.move(1) is None
