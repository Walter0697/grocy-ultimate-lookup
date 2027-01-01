from argparse import Namespace
import json
from pathlib import Path
from urllib.error import HTTPError

import pytest

from scripts import device_scanner
from scripts.scanner_outbox import ScannerOutbox, deliver_one, RECEIPT_PROTOCOL
from scripts.scanner_state import FileScannerState, write_state


def make_outbox(path):
    return ScannerOutbox(path, server='http://local-test', device_id='kitchen-pi')


def capability():
    return {'receipt_protocol': RECEIPT_PROTOCOL}


def payload(barcode='01234', mode='add', quantity=1, location_id=2):
    return dict(device_id='kitchen-pi', barcode=barcode, mode=mode, quantity=quantity, location_id=location_id)


def receipt(data, status='applied'):
    return dict(request_id=data['request_id'], event_id='server-'+data['request_id'], status=status, message=status)


def test_offline_capture_restart_and_ordered_same_id_replay(tmp_path):
    path = tmp_path / 'outbox.sqlite'
    queue = make_outbox(path)
    captured = [queue.enqueue(payload(str(i), mode='add' if i < 10 else 'remove', location_id=2 if i < 10 else 3)) for i in range(20)]
    assert len(set(captured)) == 20
    assert queue.summary() == {'queued': 20}
    sends = []
    # Failure before sending (old server), then read timeout after first write.
    assert deliver_one(queue, lambda: {}, lambda d: sends.append(d)) == 'retry'
    assert not sends
    applied = {}

    def send(data):
        sends.append(data)
        rid = data['request_id']
        if rid not in applied:
            applied[rid] = 1
            if rid == captured[0]:
                raise TimeoutError('response lost after simulated stock write')
        return receipt(data)

    assert deliver_one(queue, capability, send) == 'retry'
    queue = make_outbox(path)  # process restarted while response was lost
    for _ in range(20):
        assert deliver_one(queue, capability, send) == 'progress'
    assert deliver_one(queue, capability, send) == 'idle'
    assert list(applied) == captured
    assert sends[0] == sends[1]
    assert [x['request_id'] for x in sends[1:]] == captured
    assert queue.summary() == {'applied': 20}
    assert sends[11]['mode'] == 'remove' and sends[11]['location_id'] == 3


def test_different_destination_cannot_take_existing_queue(tmp_path):
    path = tmp_path / 'outbox.sqlite'
    make_outbox(path).enqueue(payload())
    with pytest.raises(ValueError):
        ScannerOutbox(path, server='http://different-test', device_id='kitchen-pi')
    with pytest.raises(ValueError):
        ScannerOutbox(path, server='http://local-test', device_id='other-device')


def test_pending_unknown_does_not_block_next_item(tmp_path):
    queue = make_outbox(tmp_path / 'queue.sqlite')
    id1, id2 = queue.enqueue(payload('0123')), queue.enqueue(payload('6789'))
    assert deliver_one(queue, capability, lambda d: receipt(d, 'researching')) == 'progress'
    assert deliver_one(queue, capability, lambda d: receipt(d)) == 'progress'
    assert queue.summary() == {'applied': 1, 'review': 1}
    assert queue.review_receipts()[0]['request_id'] == id1
    assert id2 != id1


def test_missing_echo_blocks_queue_without_resending(tmp_path):
    queue = make_outbox(tmp_path / 'queue.sqlite')
    queue.enqueue(payload('123')); queue.enqueue(payload('456'))
    calls = []
    assert deliver_one(queue, capability, lambda d: calls.append(d) or {'status':'applied'}) == 'blocked'
    assert deliver_one(queue, capability, lambda d: calls.append(d)) == 'blocked'
    assert len(calls) == 1
    assert queue.summary() == {'blocked': 1, 'queued': 1}


def test_processing_holds_fifo_and_failed_is_review_not_replayed(tmp_path):
    queue = make_outbox(tmp_path / 'queue.sqlite')
    first = queue.enqueue(payload('111')); second = queue.enqueue(payload('222'))
    calls = []
    for status, expected in [('processing','retry'),('failed','progress'),('applied','progress')]:
        assert deliver_one(queue, capability, lambda d: calls.append(d) or receipt(d, status)) == expected
    assert [d['request_id'] for d in calls] == [first,first,second]
    assert queue.summary() == {'applied': 1, 'review': 1}


def test_capture_retains_scan_time_mode_location_quantity(tmp_path):
    queue = make_outbox(tmp_path / 'queue.sqlite')
    state = tmp_path / 'state.json'
    args = Namespace(device_id='kitchen-pi', state_file=str(state), mode='add', quantity=1, location_id=None)
    write_state(state, FileScannerState(mode='add',quantity=2,location_id=3))
    assert device_scanner.queued_scan(args,queue,'01234')
    write_state(state, FileScannerState(mode='remove',quantity=1,location_id=5))
    assert device_scanner.queued_scan(args,queue,'01234')
    seen = []
    for _ in range(2):
        assert deliver_one(queue, capability, lambda d: seen.append(d) or receipt(d)) == 'progress'
    assert [(d['mode'],d['quantity'],d['location_id']) for d in seen] == [('add',2,3),('remove',1,5)]
    assert seen[0]['request_id'] != seen[1]['request_id']


def test_capability_http_error_never_sends_or_discards(tmp_path):
    queue = make_outbox(tmp_path / 'queue.sqlite')
    queue.enqueue(payload())
    def unavailable():
        raise HTTPError('http://test', 404, 'old server', {}, None)
    assert deliver_one(queue, unavailable, lambda d: pytest.fail('should not send')) == 'retry'
    assert queue.summary() == {'queued': 1}


def test_invalid_shared_state_fails_closed_without_stock_operation(tmp_path):
    queue = make_outbox(tmp_path / 'queue.sqlite')
    state = tmp_path/'state.json'
    args = Namespace(device_id='kitchen-pi', state_file=str(state), mode='add', quantity=1, location_id=None)
    assert not device_scanner.queued_scan(args,queue,'123')
    state.write_text('{"mode":"oops","quantity":1}')
    assert not device_scanner.queued_scan(args,queue,'123')
    state.write_text('{"mode":"remove","quantity":1,"location_id":"unknown"}')
    assert not device_scanner.queued_scan(args,queue,'123')
    assert queue.summary() == {}


def test_actual_queued_input_loop_captures_second_scan_while_delivery_waits(tmp_path, monkeypatch):
    from threading import Event
    path = tmp_path/'queue.sqlite'
    entering = Event()
    release = Event()
    second_sent = Event()
    calls = []
    monkeypatch.setattr(device_scanner,'get_capabilities',lambda *a: capability())
    monkeypatch.setattr(device_scanner,'post_heartbeat',lambda *a,**kw: {})
    monkeypatch.setattr(device_scanner,'choose_input_source',lambda *a,**kw: '/dev/mock')
    monkeypatch.setattr(device_scanner,'detect_scanner_candidate',lambda: None)
    def network(server,data,token=None):
        calls.append(data)
        if len(calls) == 1:
            entering.set()
            assert release.wait(3)
        else:
            second_sent.set()
        return receipt(data)
    monkeypatch.setattr(device_scanner,'post_scan',network)
    def scans(_):
        yield '111'
        assert entering.wait(3)
        yield '222'
        # The second barcode has already been durably queued before the first
        # network call is released. This is the same loop used with evdev.
        assert make_outbox(path).summary() == {'queued':2}
        release.set()
        assert second_sent.wait(3)
    monkeypatch.setattr(device_scanner,'iter_barcode_scans',scans)
    args = Namespace(outbox_file=str(path), outbox_status=False, barcode=None, server='http://local-test', device_id='kitchen-pi', token=None, state_file=None, mode='add', quantity=1, location_id=2, scanner_device='auto')
    assert device_scanner.run_queued(args)==0
    assert [x['barcode'] for x in calls] == ['111','222']
    assert make_outbox(path).summary() == {'applied':2}
