calls = []
results = []

def plan(config, event):
    return [{'text': event['payload']['text']}]

def execute(config, operation):
    calls.append(operation)
    return results.pop(0) if results else {'ok': True, 'result': {'id': len(calls)}}
