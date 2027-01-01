from pathlib import Path
from subprocess import run


def test_pi_service_installer_dry_run_outputs_both_units() -> None:
    script = Path("scripts/install_pi_scanner_services.sh")

    result = run(
        [
            "bash",
            str(script),
            "--dry-run",
            "--install-dir",
            "/opt/grocy-ultimate-lookup",
            "--server",
            "http://lookup.local:9290",
            "--device-id",
            "kitchen-pi",
            "--token",
            "secret-token",
            "--scanner-tty",
            "/dev/tty1",
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0
    assert "grocy-device-scanner.service" in result.stdout
    assert "grocy-gpio-state-controller.service" in result.stdout
    assert "--device-id kitchen-pi" in result.stdout
    assert "--token secret-token" in result.stdout
    assert "--server http://lookup.local:9290" in result.stdout
    assert "--input-mode auto" in result.stdout
    assert "--scanner-device auto" in result.stdout
    assert "TTYPath=/dev/tty1" in result.stdout


def test_pi_service_installer_outbox_is_opt_in():
    script = Path('scripts/install_pi_scanner_services.sh')
    base = ['bash', str(script), '--dry-run', '--state-file', '/var/lib/grocy-scanner/state.json']
    assert '--outbox-file' not in run(base, capture_output=True, text=True, check=True).stdout
    assert '--outbox-file /var/lib/grocy-scanner/outbox.sqlite3' in run(base+['--durable-outbox'], capture_output=True, text=True, check=True).stdout
