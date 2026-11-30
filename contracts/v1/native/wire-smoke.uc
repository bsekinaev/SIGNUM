'use strict';
import * as fs from 'fs';

// Synthetic producer/consumer smoke, not the CUDY agent implementation.
let fixture_dir = ARGV[0];
let mode = ARGV[1];
let session = json(fs.readfile(fixture_dir + '/session-response.json'));
let challenge = json(fs.readfile(fixture_dir + '/challenge-response.json'));
let ack = json(fs.readfile(fixture_dir + '/heartbeat-response.json'));
let error = json(fs.readfile(fixture_dir + '/error-response.json'));
if (session.schema_version != 1 || session.next_sequence != 1 ||
    session.expires_in_ms != 86400000 || challenge.schema_version != 1 ||
    challenge.sequence != 1 || challenge.expires_in_ms != 10000 ||
    ack.schema_version != 1 || ack.sequence != 1 || ack.status != 'DUPLICATE' ||
    error.schema_version != 1 || error.code != 'CHALLENGE_EXPIRED')
    exit(1);

let message = {
    schema_version: 1,
    gateway_id: 'gw_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
    boot_id: 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',
    session_id: session.session_id,
    challenge: challenge.challenge,
    sequence: challenge.sequence,
    gateway_version: '1.0.0-rc.2',
    uptime_seconds: 300,
    observations: {
        wan: { status: 'OK', sample: { sample_id: '11111111111111111111111111111111', age_seconds: 2 } },
        main: { status: 'DOWN', sample: { sample_id: '22222222222222222222222222222222', age_seconds: 3 } },
        torrent: { status: 'DOWN', sample: { sample_id: '33333333333333333333333333333333', age_seconds: 4 } },
        dns: { status: 'OK', sample: { sample_id: '44444444444444444444444444444444', age_seconds: 2 } },
        health_core: { status: 'OK', sample: { sample_id: '55555555555555555555555555555555', age_seconds: 1 } },
        lan_egress: { status: 'UNKNOWN' }
    }
};
if (mode == 'invalid')
    message.observations.lan_egress = { status: 'OK' };
else if (mode != 'valid')
    exit(2);
print(sprintf('%J', message), '\n');
