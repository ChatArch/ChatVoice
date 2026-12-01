import asyncio

import httpx

from test_meeting_audio_storage import audio_app, _login, _meeting_payload


def test_recording_switch_is_free_while_blank_and_locks_once_capture_starts(audio_app):
    async def flow():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=audio_app.app), base_url='https://app.example.test') as client:
            csrf = await _login(client, audio_app, 'enable-once@example.test')
            path = '/api/meetings/enable-once'
            blank = await client.put(path, headers=csrf, json=_meeting_payload(meeting_mode='recognition'))
            assert blank.status_code == 200 and blank.json()['mode_locked'] is False
            # Before anything is recorded the switch can be turned on and off freely.
            enabled = await client.put(path, headers=csrf, json=_meeting_payload(meeting_mode='recording'))
            assert enabled.status_code == 200, enabled.text
            assert enabled.json()['mode_locked'] is False and enabled.json()['capture_state'] == 'blank'
            assert (await client.get(path)).json()['meeting_mode'] == 'recording'
            disabled = await client.put(path, headers=csrf, json=_meeting_payload(meeting_mode='recognition', audio_retention=False))
            assert disabled.status_code == 200, disabled.text
            assert disabled.json()['meeting_mode'] == 'recognition' and disabled.json()['mode_locked'] is False
            again = await client.put(path, headers=csrf, json=_meeting_payload(meeting_mode='recording'))
            assert again.status_code == 200 and again.json()['meeting_mode'] == 'recording'
            # Starting the capture locks the choice for this meeting.
            started = await client.post(path + '/capture/start', headers=csrf, json={'meeting_mode':'recording','capture_token':'one-way-capture'})
            assert started.status_code == 200, started.text
            reopened = await client.get(path)
            assert reopened.json()['meeting_mode'] == 'recording' and reopened.json()['mode_locked']
            rejected = await client.put(path, headers=csrf, json=_meeting_payload(meeting_mode='recognition', audio_retention=False))
            assert rejected.status_code == 409
            repeated = await client.post(path + '/capture/start', headers=csrf, json={'meeting_mode':'recording','capture_token':'different-capture'})
            assert repeated.status_code == 409
    asyncio.run(asyncio.wait_for(flow(), 15))
