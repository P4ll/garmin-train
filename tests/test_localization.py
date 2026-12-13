def test_russian_help_does_not_change_the_default_language(run_cli):
    code, out, err = run_cli("--lang", "ru", "--help")
    assert code == 0, err
    assert "Использование:" in out
    assert "Команды:" in out
    assert "Последние силовые тренировки и их ID." in out

    code, out, err = run_cli("--lang", "ru", "review", "-h")
    assert code == 0, err
    assert "Правка силовой тренировки по ID или последней через latest." in out
    assert "Имя сохранённой программы или путь к .txt/.toml." in out
    assert "Показать справку и выйти." in out

    code, out, err = run_cli("--help")
    assert code == 0, err
    assert "List recent strength workouts and their IDs." in out


def test_russian_catalog_preserves_codes_and_accepts_english_search_terms(run_cli):
    code, out, err = run_cli("--lang", "ru", "catalog", "T-Bar Row", "--muscle", "Lats", "--tsv")
    assert code == 0, err
    assert out.startswith("Код Garmin\tНазвание\t")
    assert any(line.startswith("ROW/T_BAR_ROW\tТяга Т-грифа\t") and "Широчайшие" in line
               for line in out.splitlines())


def test_russian_invalid_sort_option(run_cli):
    code, _, err = run_cli("--lang", "ru", "catalog", "--sort", "invalid")
    assert code == 2
    assert "Ошибка: Недопустимое значение для" in err
    assert "--sort" in err


def test_russian_first_login_requires_terminal(run_cli):
    code, _, err = run_cli("--lang", "ru", "activities")
    assert code == 1
    assert "Для первого входа Garmin запусти команду в терминале." in err


def test_russian_invalid_export_dates_leave_no_file(run_cli, tmp_path):
    code, _, err = run_cli("--lang", "ru", "export", "2026-12-02", "2026-12-01", tmp_path / "out.csv")
    assert code == 1
    assert "Конец периода раньше начала." in err
    assert not (tmp_path / "out.csv").exists()
