import json
import os
import sqlite3
import time
from contextlib import closing
from datetime import date, timedelta
from secrets import token_urlsafe
from tempfile import NamedTemporaryFile
from threading import Lock

from flask import flash, redirect, render_template, request, send_file, session, url_for
from garminconnect import Garmin

from garmin_train import chatgpt, plan, web_programs
from garmin_train.programs import load_counted_program
from garmin_train.repositories import files
from garmin_train.repositories.garmin import GARMIN_ERRORS, TOKEN_FILE


def preferences(root):
    path = root / 'preferences.json'
    return files.read_json(path) if path.is_file() else {}


def sync_status(root):
    path = root / 'sync-status.json'
    return files.read_json(path) if path.is_file() else {}


def _schedule(root):
    days, selected = plan.calendar_defaults(root)
    choices = selected.copy()
    for reference in [*files.list_programs(), *web_programs.user_programs(root).values()]:
        ref = str(reference)
        if ref not in choices:
            try:
                choices[ref] = load_counted_program(root, ref)[0]
            except ValueError:
                continue  # Numbered review templates cannot be scheduled.
    return days, selected, choices


def _save_schedule(root, days, programs):
    path = root / 'plan.toml'
    with NamedTemporaryFile(mode='w', encoding='utf-8', dir=root, delete_on_close=False) as temp:
        for key, values in [('weekdays', days), ('programs', programs)]:
            temp.write(f'{key} = {json.dumps(values, ensure_ascii=False)}\n')
        temp.flush()
        os.fsync(temp.fileno())
        temp.close()
        os.replace(temp.name, path)


def register(app, root):
    pending = None
    login_lock = Lock()

    @app.get('/settings')
    def settings():
        days, selected, choices = _schedule(root)
        today = date.today()
        chat_path = root / 'chatgpt' / 'state.json'
        try:
            chat_connected = chat_path.is_file() and bool(chatgpt._read_state(chat_path).get('client_id'))
        except ValueError:
            chat_connected = False
        return render_template('settings.html', days=days, weekdays=plan._WEEKDAYS, selected=selected,
                               choices=choices, today=today, start=today - timedelta(days=13),
                               status=sync_status(root), connected=(root / TOKEN_FILE).is_file(),
                               chat_connected=chat_connected,
                               mfa=pending and pending[0] == session.get('challenge') and pending[1] > time.monotonic())

    @app.post('/settings')
    def save_settings():
        theme = request.form.get('theme')
        if theme not in ('auto', 'light', 'dark'):
            raise ValueError('Выбери оформление из списка.')
        options = {key: key in request.form for key in ('auto', 'pounds')}
        files.write_json(root / 'preferences.json', options | {'theme': theme})
        flash('Настройки сохранены.', 'success')
        return redirect(url_for('settings'), 303)

    @app.post('/settings/schedule')
    def save_schedule():
        _, _, choices = _schedule(root)
        days = list(dict.fromkeys(request.form.getlist('weekday')))
        programs = list(dict.fromkeys(request.form.getlist('program')))
        if not days or not programs or set(days).difference(plan._WEEKDAYS) or set(programs).difference(choices):
            raise ValueError('Выбери дни недели и хотя бы одну программу из списка.')
        _save_schedule(root, days, programs)
        flash('Новое расписание действует для неподтверждённых недель.', 'success')
        return redirect(url_for('settings'), 303)

    @app.post('/settings/garmin')
    def login_garmin():
        nonlocal pending
        if not login_lock.acquire(blocking=False):
            raise ValueError('Вход уже выполняется.')
        try:
            if 'code' in request.form:
                if not pending or pending[0] != session.pop('challenge', None) or pending[1] <= time.monotonic():
                    raise ValueError('Время для ввода кода истекло. Войди заново.')
                state, pending = pending[2], None
                api = Garmin()
                api.resume_login(state, request.form['code'].strip())
            else:
                email, password = request.form.get('email', '').strip(), request.form.get('password', '')
                if not email or not password:
                    raise ValueError('Введи почту и пароль Garmin.')
                api = Garmin()
                # Never load existing cached credentials instead of checking this sign-in.
                result, state = api.client.login(email, password, return_on_mfa=True)
                pending = None
                if result == 'needs_mfa':
                    session['challenge'] = token_urlsafe(24)
                    pending = session['challenge'], time.monotonic() + 300, state
                    return redirect(url_for('settings', _anchor='garmin'), 303)
            if not api.client.di_token:
                raise ValueError('Garmin не выдал токен для сохранения входа.')
            path = root / TOKEN_FILE
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            api.client.dump(str(path))
            (root / 'sync-status.json').unlink(missing_ok=True)
            flash('Вход в Garmin выполнен.', 'success')
            return redirect(url_for('home'), 303)
        except GARMIN_ERRORS:
            raise ValueError('Не удалось войти в Garmin. Проверь данные входа и соединение.') from None
        finally:
            login_lock.release()

    @app.post('/settings/chatgpt')
    def login_chatgpt():
        chatgpt.login(root)
        flash('Вход в ChatGPT выполнен.', 'success')
        return redirect(url_for('settings'), 303)

    @app.post('/settings/backup')
    def database_backup():
        with files.training_database(root):
            pass  # Initialize the journal before opening the read-only backup source.
        source = (root / 'training.sqlite3').resolve().as_uri() + '?mode=ro'
        with NamedTemporaryFile(dir=root, suffix='.sqlite3') as temp:
            with closing(sqlite3.connect(source, uri=True)) as db, closing(sqlite3.connect(temp.name)) as target:
                db.backup(target)
            return send_file(open(temp.name, 'rb'), as_attachment=True,
                             download_name=f'training-{date.today()}.sqlite3', mimetype='application/vnd.sqlite3')
