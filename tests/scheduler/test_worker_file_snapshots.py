import pytest

from cointos_scheduler import worker


@pytest.mark.parametrize('mode', ['opencode', 'request'])
@pytest.mark.parametrize('marker', ['directory', 'file', None])
def test_file_snapshots_follow_workspace(tmp_path, mode, marker):
    project = tmp_path / 'project'
    child = project / 'src'
    child.mkdir(parents=True)
    if marker == 'directory':
        (project / '.git').mkdir()
    elif marker == 'file':
        (project / '.git').write_text('gitdir: ../metadata')
    backend = {'mode': mode, 'provider': 'fixture', 'model': 'fixture', 'snapshots': True}
    instance = {'station': {'directory': str(child)}, 'backend': 'fixture'}
    settings = worker.settings(instance, 'http://fixture', 'test', {'backends': {'fixture': backend}})
    if marker:
        assert settings['snapshots'] is False
    else:
        assert 'snapshots' not in settings
    assert backend['snapshots'] is True
