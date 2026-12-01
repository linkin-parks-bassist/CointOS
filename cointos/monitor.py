"""Read-only terminal view of public event/runtime receipts."""
from collections import Counter
import curses
import textwrap
import time


def snapshot(api):
    identities = api('events', 'identities')
    instances = api('runtime', 'instances')
    return {'identities': identities, 'instances': instances,
        'requests': {item['id']: api('runtime', 'instances/' + item['id'] + '/status')['requests'] for item in instances},
        'contexts': {item['id']: api('events', 'identities/' + item['id'] + '/context') for item in identities},
        'prefixes': {item['id']: api('runtime', 'instances/' + item['id'] + '/context') for item in instances},
        'sources': api('events', 'source_status'), 'deliveries': api('events', 'deliveries'),
        'events': api('events', 'events')}


def lines(state, width, label="agent"):
    output = ['AGENT ' + label.upper() + ' | live view | q quits this window; agents keep running',
        'events -> subscriptions -> retained OpenCode sessions -> model -> replies', '']
    instances = {item['id']: item for item in state['instances']}
    for identity in state['identities']:
        instance = instances.get(identity['instance'], {})
        requests = state['requests'].get(identity['instance'], [])
        counts = ', '.join(str(n) + ' ' + status for status, n in Counter(item['state'] for item in requests).items()) or 'no requests'
        window = state.get('contexts', {}).get(identity['id'])
        prefix = state.get('prefixes', {}).get(identity['instance'])
        if window and window.get('policy'):
            output.append('Event window: ' + str(len(window['events'])) + '/' + str(window['policy']['max_events'])
                + ' | front trim=' + str(window['policy']['trim_events'])
                + (' | cached boundary=' + str(prefix['prefix_messages']) + ' messages' if prefix else ''))
        output.extend([identity['id'] + ' | identity=' + identity['state'] + ' | runtime=' + instance.get('state', 'unavailable'),
            '  station=' + identity['station'] + ' | backend=' + instance.get('backend', '?') + ' | ' + counts,
            '  session=' + instance.get('session', '?') + ' | worker=' + str(instance.get('pid', '?'))])
    deliveries = Counter(item['status'] for item in state['deliveries'])
    output.extend(['', 'Sources: ' + str(sum(bool(item.get('ok')) for item in state['sources'])) + '/' + str(len(state['sources'])) + ' healthy',
        'Deliveries: ' + (', '.join(str(n) + ' ' + status for status, n in deliveries.items()) or 'none'), '', 'Recent events and replies:'])
    for event in state['events'][-8:]:
        payload = event.get('payload', {})
        text = '[' + str(event['seq']) + '] ' + event['stream'] + ' / ' + event['type'] + ' / ' + event['publisher']
        output.append(text)
        detail = payload.get('text') or payload.get('path')
        if detail:
            output.extend('  ' + line for line in textwrap.wrap(detail, max(10, width - 4))[:4])
    errors = [item.get('error') for item in state['sources'] + state['deliveries'] if item.get('error')]
    if errors:
        output.extend(['', 'Errors:'] + errors[-3:])
    return output


def run(api, once=False, label="agent"):
    if once:
        print('\n'.join(lines(snapshot(api), 100, label)))
        return
    def display(screen):
        screen.nodelay(True)
        curses.curs_set(0)
        content = ['Connecting to agent services...']
        due = 0
        while True:
            height, width = screen.getmaxyx()
            if time.monotonic() >= due:
                try:
                    content = lines(snapshot(api), width, label)
                except Exception as error:
                    content = ['AGENT ' + label.upper() + ' | service unavailable | q quits', str(error), 'Retrying...']
                due = time.monotonic() + 2
            screen.erase()
            for row, line in enumerate(content[:max(0, height - 1)]):
                try:
                    screen.addnstr(row, 0, line.replace('\n', ' '), max(0, width - 1))
                except curses.error:
                    pass
            screen.refresh()
            key = screen.getch()
            if key in (ord('q'), ord('Q'), 27):
                return
            time.sleep(.1)
    try:
        curses.wrapper(display)
    except KeyboardInterrupt:
        pass
