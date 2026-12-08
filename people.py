"""One row per email, retaining every event registration and field value."""


def external_email(value):
    email = str(value or '').strip().casefold()
    if '@' not in email:
        return False
    return 'abrisdc' not in email.rsplit('@', 1)[1].split('.')


def collect_people(events, *, include_internal=False):
    people = {}
    for event in events:
        if event.get('registrations') is None:
            continue
        for contact in event.get('contacts', []):
            email = str(contact.get('email') or '').strip().casefold()
            if '@' not in email or (not include_internal and not external_email(email)):
                continue
            person = people.setdefault(email, {
                'email': email, 'names': [], 'phones': [], 'companies': [],
                'job_titles': [], 'countries': [], 'selzy_ids': [],
                'email_statuses': [], 'events': [], 'internal': not external_email(email),
            })
            for source, target in (('name', 'names'), ('phone', 'phones'),
                                   ('company', 'companies'), ('job_title', 'job_titles'),
                                   ('country', 'countries'), ('selzy_id', 'selzy_ids'),
                                   ('email_status', 'email_statuses')):
                value = str(contact.get(source) or '').strip()
                if value and value != 'Не указана' and value not in person[target]:
                    person[target].append(value)
            person['events'].append({
                'id': event['id'], 'title': event['title'],
                'registered_at': contact.get('registered_at'),
                'source': contact.get('source'),
                'list_ids': contact.get('list_ids', []),
                'utm_medium': contact.get('utm_medium'),
                'utm_campaign': contact.get('utm_campaign'),
                'utm_content': contact.get('utm_content'),
                'source_evidence': contact.get('source_evidence'),
                'in_invitation_base': contact.get('in_invitation_base'),
            })
    rows = sorted(people.values(), key=lambda p: (p['names'][0].casefold() if p['names'] else p['email'], p['email']))
    for row in rows:
        row['events'].sort(key=lambda e: (e['registered_at'] or '', e['title']))
    return rows
