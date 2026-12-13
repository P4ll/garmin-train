import re
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from unittest.mock import Mock

import pytest
from garminconnect import GarminConnectAuthenticationError

from garmin_train import chatgpt, plan, web_settings
from garmin_train.repositories import files
from garmin_train.repositories.garmin import TOKEN_FILE, GarminRepository
from garmin_train.web import create_app


def _client(root):
    app = create_app(root)
    app.config.update(TESTING=True, SERVER_NAME="127.0.0.1")
    return app.test_client()


@pytest.fixture
def client(tmp_path):
    return _client(tmp_path)


def _post(client, path, **data):
    csrf = re.search(r'name="csrf" value="([^"]+)"', client.get('/').text)[1]
    return client.post(path, data={"csrf": csrf, **data}, follow_redirects=True)


def test_home_scopes_volume_and_backup_includes_private_journal_not_tokens(client, tmp_path):
    today = date.today()
    for i in range(1, 8):
        day = today if i < 7 else today - timedelta(days=7)
        files.save_workout(tmp_path, i, {"date": str(day), "activity_id": i, "program": "<Жим>",
                                       "sets": [[1, "", 10, 40, 10], [2, "Тяга", None, None, None]]})
    home = client.get('/').text
    assert '2400 кг' in home and home.count('&lt;Жим&gt;') == 5 and 'Проверить: 1' in home
    assert client.post('/settings/backup').status_code == 403
    response = _post(client, '/settings/backup')
    assert 'attachment;' in response.headers['Content-Disposition']
    with closing(sqlite3.connect(':memory:')) as db:
        db.deserialize(response.data)
        assert db.execute('SELECT count(*) FROM workouts').fetchone() == (7,)
        assert db.execute('PRAGMA integrity_check').fetchone() == ('ok',)
    response.close()


def test_settings_save_schedule_and_reject_unknown_paths(client, tmp_path):
    response = _post(client, '/settings', theme='dark', pounds='on')
    assert 'data-theme="dark"' in response.text and '0 фунт.' in client.get('/').text
    response = _post(client, '/settings/schedule', weekday=['wed', 'sat'], program=['back', 'legs'])
    assert response.status_code == 200
    assert plan.calendar_defaults(tmp_path)[0] == [2, 5]
    assert _post(client, '/settings/schedule', weekday='sun', program='/etc/private.toml').status_code == 400
    assert plan.calendar_defaults(tmp_path)[0] == [2, 5]


def test_auto_import_is_throttled_manual_dates_and_errors(client, tmp_path, monkeypatch):
    today = date.today()
    token = tmp_path / TOKEN_FILE
    token.parent.mkdir()
    token.touch()
    api = Mock()
    api.strength_activity_page.return_value = []
    monkeypatch.setattr(GarminRepository, 'resume', lambda root: api)
    assert _post(client, '/sync', auto='1').json == {'refresh': True}
    api.strength_activity_page.assert_called_once_with(today - timedelta(days=13), today + timedelta(days=1), 0)
    assert _post(client, '/sync', auto='1').status_code == 204
    assert _post(client, '/sync', start=today, end=today - timedelta(days=1)).status_code == 400
    api.strength_activity_page.assert_called_once()
    start = today - timedelta(days=50)
    assert _post(client, '/sync', start=start, end=start).status_code == 200
    api.strength_activity_page.assert_called_with(start, start + timedelta(days=1), 0)
    api.strength_activity_page.side_effect = GarminConnectAuthenticationError('private')
    result = _post(client, '/sync', start=start, end=start)
    assert 'Синхронизация неполная' in result.text and 'private' not in result.text
    assert web_settings.sync_status(tmp_path)['success']


def test_settings_login_does_not_publish_secrets_or_replace_token_on_failure(client, tmp_path, monkeypatch):
    api = Mock()
    api.client.login.side_effect = GarminConnectAuthenticationError('private-response')
    monkeypatch.setattr(web_settings, 'Garmin', lambda: api)
    response = _post(client, '/settings/garmin', email='me@example.org', password='private-password')
    assert response.status_code == 400 and 'private' not in response.text
    api.client.dump.assert_not_called()
    login = Mock()
    monkeypatch.setattr(chatgpt, 'login', login)
    assert client.post('/settings/chatgpt').status_code == 403
    login.assert_not_called()
    assert 'Вход в ChatGPT выполнен' in _post(client, '/settings/chatgpt').text
    login.assert_called_once_with(tmp_path)


def test_login_mfa_bound_to_browser_and_no_password_in_html(client, tmp_path, monkeypatch):
    api = Mock()
    api.client.login.return_value = ('needs_mfa', {'challenge': 'private-state'})
    monkeypatch.setattr(web_settings, 'Garmin', lambda *args, **kwargs: api)
    page = _post(client, '/settings/garmin', email='local@example.org', password='private-password')
    assert 'Код подтверждения' in page.text and 'private' not in page.text
    assert _post(_client(tmp_path), '/settings/garmin', code='1234').status_code == 400
    api.client.dump.assert_not_called()
    assert _post(client, '/settings/garmin', code='1234').status_code == 200
    api.resume_login.assert_called_once_with({'challenge': 'private-state'}, '1234')
    api.client.dump.assert_called_once_with(str(tmp_path / TOKEN_FILE))
    assert _post(client, '/settings/garmin', code='1234').status_code == 400


def test_chat_can_be_reopened_with_journal_access_after_restart(client, tmp_path, monkeypatch):
    reply = Mock(return_value='Текст ответа')
    monkeypatch.setattr(chatgpt, 'coach_reply', reply)
    assert _post(client, '/coach/chat', message='Первый вопрос').status_code == 200
    assert 'Первый вопрос' not in _post(client, '/coach/chat', action='clear').text
    client = _client(tmp_path)
    history = client.get('/coach/history').text
    assert 'Первый вопрос' in history
    link = re.search('href="(/coach/chat[?]chat=[^"]+)"', history)[1]
    chat = client.get(link).text
    assert 'Текст ответа' in chat
    assert reply.call_count == 1
    key = re.search(r'name="chat" value="([^"]+)"', chat)[1]
    assert _post(client, '/coach/chat', chat=key, message='Другой вопрос').status_code == 200
    assert reply.call_args.args[1] == (
        ('user', 'Первый вопрос'), ('assistant', 'Текст ответа'), ('user', 'Другой вопрос'),
    )
    assert reply.call_args.kwargs['journal_read']('{"date_from":null,"date_to":null,"limit":1,"offset":0}') == {
        "workouts": [], "next_offset": None,
    }


@pytest.mark.parametrize('missing_id', [True, False])
def test_gym_does_not_send_latest_workout_on_upload_error(client, tmp_path, monkeypatch, missing_id):
    today = date.today()
    plan.save_week(tmp_path, plan.week_start(today), {today: 'back'})
    api = Mock()
    api.upload_workout.return_value = {} if missing_id else {'workoutId': 42}
    api.push_workout_to_device.side_effect = GarminConnectAuthenticationError('private')
    monkeypatch.setattr(GarminRepository, 'resume', lambda root: GarminRepository(api))
    version = re.search(r'name="version" value="([^"]+)"', client.get('/gym').text)[1]
    response = _post(client, '/gym', version=version, confirm='yes')
    assert response.status_code == 400 and 'private' not in response.text
    if missing_id:
        api.push_workout_to_device.assert_not_called()
    else:
        assert 'Программа 42 создана' in response.text
        api.push_workout_to_device.assert_called_once_with(42)


def test_gym_export_escapes_titles_and_sends_only_confirmed_snapshot(client, tmp_path, monkeypatch):
    today = date.today()
    path = tmp_path / 'plan-a.toml'
    path.write_text('name="</script><script>alert(1)</script>"\n[[exercises]]\nname="Жим"\n'
                    'garmin="BENCH_PRESS/BARBELL_BENCH_PRESS"\nsets=2\nreps=[12,10]\n'
                    'weight_kg=[40,42.5]\nrest_seconds=60\n', encoding='utf-8')
    plan.save_week(tmp_path, plan.week_start(today), {today: str(path)})
    api = Mock()
    api.upload_workout.return_value = {'workoutId': 96}
    monkeypatch.setattr(GarminRepository, 'resume', lambda root: GarminRepository(api))
    page = client.get('/gym')
    version = re.search(r'name="version" value="([^"]+)"', page.text)[1]
    offline = client.get('/gym?offline=1')
    assert 'attachment' in offline.headers['Content-Disposition']
    assert '<script>alert(1)' not in offline.text and 'csrf' not in offline.text
    assert '42,5' in offline.text
    assert '42,5' in client.get('/calendar').text
    assert 'Цели заданы в программе.' in page.text
    assert _post(client, '/gym', version=version).status_code == 400
    assert _post(client, '/gym', version='old', confirm='yes').status_code == 400
    api.upload_workout.assert_not_called()
    response = _post(client, '/gym', version=version, confirm='yes')
    assert 'Garmin принял запрос' in response.text
    steps = api.upload_workout.call_args.args[0]['workoutSegments'][0]['workoutSteps']
    assert [s['endConditionValue'] for s in steps] == [12, 60, 10]
    assert steps[2]['weightValue'] == 42500
    api.push_workout_to_device.assert_called_once_with(96)
    assert _post(client, '/gym', version=version, confirm='yes').status_code == 400
    api.upload_workout.assert_called_once()
