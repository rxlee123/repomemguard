"""Run against a built Docker image: python tests/docker_stdio.py IMAGE."""
import json
import subprocess
import sys


def smoke(image, *command):
    requests = [
        ('initialize', {'protocolVersion': '2025-06-18'}),
        ('notifications/initialized', {}),
        ('tools/list', {}),
        ('tools/call', {'name': 'memory_record', 'arguments': {
            'kind': 'fix', 'title': 'Writable storage', 'body': 'Docker smoke test'}}),
    ]
    messages = []
    for number, (method, params) in enumerate(requests):
        message = dict(jsonrpc='2.0', method=method, params=params)
        if not method.startswith('notifications/'):
            message['id'] = number
        messages.append(json.dumps(message))
    result = subprocess.run(['docker', 'run', '--rm', '-i', image, *command],
                            text=True, input='\n'.join(messages) + '\n',
                            capture_output=True, timeout=45)
    assert result.returncode == 0, result.stderr
    assert 'PermissionError' not in result.stdout + result.stderr, result
    replies = [json.loads(line) for line in result.stdout.splitlines()]
    assert [r['id'] for r in replies] == [0, 2, 3], replies
    info, listing, write = [r['result'] for r in replies]
    assert any(t['name'] == 'memory_record' for t in listing['tools'])
    assert not write.get('isError'), write
    print(command or 'default', info['serverInfo'], len(listing['tools']), write)


if __name__ == '__main__':
    smoke(sys.argv[1])
    smoke(sys.argv[1], 'rmg', '--db', '/home/mcp/memory.db', 'serve')
