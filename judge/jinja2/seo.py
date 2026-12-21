import html
import json
import re

from django.conf import settings
from django.urls import reverse
from django.utils.html import strip_tags
from markupsafe import Markup

from . import registry


def _site_url(request):
    use_https = getattr(settings, 'DMOJ_SSL', 0)
    if use_https == 1:
        scheme = 'https' if request.is_secure() else 'http'
    elif use_https > 1:
        scheme = 'https'
    else:
        scheme = 'http'
    domain = getattr(settings, 'DMOJ_CANONICAL', '') or request.get_host()
    return f'{scheme}://{domain}'


def _absolute(base, path):
    if not path:
        return base + '/'
    path = str(path)
    if path.startswith(('http://', 'https://')):
        return path
    if not path.startswith('/'):
        path = '/' + path
    return base + path


def _clean(value, limit=None):
    if value is None:
        return ''
    value = str(value)
    if value.strip() in ('', 'None'):
        return ''
    value = html.unescape(strip_tags(value))
    value = re.sub(r'!\[[^\]]*\]\([^)]*\)', ' ', value)
    value = ' '.join(value.split())
    if limit and len(value) > limit:
        value = value[:limit - 1].rstrip() + '…'
    return value


def _iso(value):
    if value is None:
        return None
    try:
        return value.isoformat()
    except AttributeError:
        return str(value)


def _jsonld_script(data):
    payload = json.dumps(data, ensure_ascii=False, separators=(',', ':'))
    payload = (payload.replace('<', '\\u003c').replace('>', '\\u003e')
               .replace('&', '\\u0026').replace('\u2028', '\\u2028').replace('\u2029', '\\u2029'))
    return Markup('<script type="application/ld+json">%s</script>' % payload)


@registry.filter
def jsonld(data):
    return _jsonld_script(data)


@registry.function
def seo_robots_meta(request, noindex=False):
    if noindex:
        return 'noindex, nofollow'
    path = getattr(request, 'path', '') or ''
    noindex_prefixes = (
        '/submission', '/submissions', '/src/', '/ticket', '/tickets', '/accounts/',
        '/registration/', '/login', '/logout', '/edit/', '/data/', '/tasks/',
        '/widgets', '/admin', '/api', '/judge-select2', '/stats', '/comments',
        '/quiz/session', '/quiz/exams/session', '/quiz/manage', '/quiz/class', '/quiz/import',
    )
    if path.startswith(noindex_prefixes):
        return 'noindex, nofollow'
    if path.startswith('/problem/') and any(
        part in path for part in ('/submit', '/submissions', '/rank', '/data', '/clone', '/tickets', '/manage')
    ):
        return 'noindex, nofollow'
    if path.startswith('/contest/') and any(
        part in path for part in ('/submissions', '/rank', '/join', '/leave', '/clone', '/moss',
                                  '/stats', '/participation', '/themis', '/quick_edit')
    ):
        return 'noindex, nofollow'
    if path.startswith('/user/') and '/submissions' in path:
        return 'noindex, nofollow'
    if path.startswith('/organization/') and any(
        part in path for part in ('/edit', '/join', '/kick', '/leave', '/request', '/users')
    ):
        return 'noindex, nofollow'
    return 'index, follow, max-image-preview:large, max-snippet:-1, max-video-preview:-1'


def _breadcrumb(base, items):
    elements = []
    for position, item in enumerate(items, 1):
        if isinstance(item, dict):
            name, url = item.get('name'), item.get('url')
        else:
            name, url = item
        entry = {
            '@type': 'ListItem',
            'position': position,
            'name': _clean(name, 150),
        }
        if url:
            entry['item'] = _absolute(base, url)
        elements.append(entry)
    return {
        '@context': 'https://schema.org',
        '@type': 'BreadcrumbList',
        'itemListElement': elements,
    }


def _page_graph(base, nodes, items):
    graph = [node for node in nodes if node]
    if items:
        graph.append(_breadcrumb(base, items))
    return _jsonld_script({'@context': 'https://schema.org', '@graph': graph})


def _organization_ref(base):
    return {'@id': base + '/#organization'}


def _website_ref(base):
    return {'@id': base + '/#website'}


@registry.function
def seo_image_url(request, image=None, site_config=None):
    base = _site_url(request)
    if image:
        return _absolute(base, image)
    if site_config is not None:
        try:
            if site_config.logo:
                return _absolute(base, site_config.logo.url)
        except Exception:
            pass
    return _absolute(base, '/static/preview.png')


@registry.function
def seo_base_jsonld(request, site_config=None, site_name=None, site_long_name=None, description=None):
    base = _site_url(request)
    name = _clean(site_name or getattr(settings, 'SITE_NAME', 'FPTOJ'), 100)
    long_name = _clean(site_long_name or name, 150)
    logo = '/static/icons/logo.png'
    if site_config is not None:
        try:
            if site_config.logo:
                logo = site_config.logo.url
        except Exception:
            pass
    desc = _clean(description, 300) or 'Nền tảng thực hành lập trình và luyện thi môn Tin học trực tuyến.'
    website = {
        '@type': 'WebSite',
        '@id': base + '/#website',
        'name': name,
        'alternateName': long_name,
        'url': base + '/',
        'description': desc,
        'inLanguage': getattr(settings, 'LANGUAGE_CODE', 'vi'),
        'publisher': _organization_ref(base),
        'potentialAction': {
            '@type': 'SearchAction',
            'target': base + '/problems/?search={search_term_string}',
            'query-input': 'required name=search_term_string',
        },
    }
    organization = {
        '@type': 'Organization',
        '@id': base + '/#organization',
        'name': name,
        'alternateName': long_name,
        'url': base + '/',
        'logo': {
            '@type': 'ImageObject',
            'url': _absolute(base, logo),
        },
    }
    return _jsonld_script({'@context': 'https://schema.org', '@graph': [website, organization]})


@registry.function
def seo_problem_jsonld(request, problem, title=None, description=None, language=None, editorial=False, image=None):
    base = _site_url(request)
    code = getattr(problem, 'code', '')
    path = reverse('problem_editorial' if editorial else 'problem_detail', args=[code])
    url = _absolute(base, path)
    title_text = _clean(title or getattr(problem, 'name', ''), 200) or code
    desc_text = _clean(description or getattr(problem, 'summary', '') or getattr(problem, 'description', ''), 300)
    if not desc_text:
        desc_text = f'Bài tập {title_text} trên {getattr(settings, "SITE_NAME", "FPTOJ")}.'

    group_name = ''
    try:
        if getattr(problem, 'group', None):
            group_name = _clean(problem.group.full_name, 150)
    except Exception:
        pass

    problem_types = []
    try:
        problem_types = [str(t) for t in (getattr(problem, 'types_list', None) or []) if t]
    except Exception:
        pass

    keywords = ', '.join(filter(None, [group_name, ', '.join(problem_types)]))
    published = _iso(getattr(problem, 'date', None))

    node = {
        '@type': ['LearningResource', 'TechArticle'],
        '@id': url + ('#editorial' if editorial else '#problem'),
        'name': title_text,
        'headline': title_text,
        'description': desc_text,
        'url': url,
        'mainEntityOfPage': {'@type': 'WebPage', '@id': url},
        'isPartOf': _website_ref(base),
        'publisher': _organization_ref(base),
        'author': _organization_ref(base),
        'inLanguage': language or getattr(settings, 'LANGUAGE_CODE', 'vi'),
        'learningResourceType': 'Editorial / Solution' if editorial else 'Programming Problem',
        'educationalLevel': 'Beginner to Advanced',
        'image': _absolute(base, image or '/static/preview.png'),
    }
    if group_name:
        node['about'] = {'@type': 'Thing', 'name': group_name}
    if keywords:
        node['keywords'] = keywords
    if published:
        node['datePublished'] = published
        node['dateModified'] = published

    problem_path = reverse('problem_detail', args=[code])
    items = [
        ('Trang chủ', '/'),
        ('Bài tập', reverse('problem_list')),
        (title if not editorial else _clean(getattr(problem, 'name', ''), 150) or code, problem_path),
    ]
    if editorial:
        items.append((title_text, path))
    return _page_graph(base, [node], items)


@registry.function
def seo_contest_jsonld(request, contest, description=None):
    base = _site_url(request)
    path = reverse('contest_view', args=[contest.key])
    url = _absolute(base, path)
    name = _clean(getattr(contest, 'name', ''), 200)
    desc = _clean(description or getattr(contest, 'summary', '') or getattr(contest, 'description', ''), 300)
    if not desc:
        desc = f'Kỳ thi {name} trên {getattr(settings, "SITE_NAME", "FPTOJ")}.'

    node = {
        '@type': 'Event',
        '@id': url + '#event',
        'name': name,
        'description': desc,
        'url': url,
        'eventStatus': 'https://schema.org/EventScheduled',
        'eventAttendanceMode': 'https://schema.org/OnlineEventAttendanceMode',
        'location': {'@type': 'VirtualLocation', 'url': url},
        'organizer': _organization_ref(base),
        'mainEntityOfPage': {'@type': 'WebPage', '@id': url},
        'inLanguage': getattr(settings, 'LANGUAGE_CODE', 'vi'),
    }
    start = getattr(contest, 'start_time', None)
    end = getattr(contest, 'end_time', None)
    if start:
        node['startDate'] = _iso(start)
    if end and getattr(end, 'year', 0) < 2100:
        node['endDate'] = _iso(end)
    if not getattr(contest, 'is_private', False) and not getattr(contest, 'is_organization_private', False):
        node['isAccessibleForFree'] = True

    return _page_graph(base, [node], [
        ('Trang chủ', '/'),
        ('Kỳ thi', reverse('contest_list')),
        (name, path),
    ])


@registry.function
def seo_blog_jsonld(request, post, description=None, image=None):
    base = _site_url(request)
    path = reverse('blog_post', args=[post.id, post.slug])
    url = _absolute(base, path)
    title = _clean(getattr(post, 'title', ''), 200)
    desc = _clean(description or getattr(post, 'summary', '') or getattr(post, 'content', ''), 300)

    authors = []
    try:
        for author in post.authors.select_related('user').all():
            person = {
                '@type': 'Person',
                'name': _clean(author.display_name or author.user.username, 100),
                'url': _absolute(base, reverse('user_page', args=[author.user.username])),
            }
            authors.append(person)
    except Exception:
        pass
    if not authors:
        authors = [_organization_ref(base)]

    published = _iso(getattr(post, 'publish_on', None))
    node = {
        '@type': 'BlogPosting',
        '@id': url + '#article',
        'headline': title,
        'name': title,
        'description': desc,
        'url': url,
        'mainEntityOfPage': {'@type': 'WebPage', '@id': url},
        'isPartOf': _website_ref(base),
        'publisher': _organization_ref(base),
        'author': authors,
        'inLanguage': getattr(settings, 'LANGUAGE_CODE', 'vi'),
        'image': _absolute(base, image or '/static/preview.png'),
    }
    if published:
        node['datePublished'] = published
        node['dateModified'] = published

    return _page_graph(base, [node], [
        ('Trang chủ', '/'),
        ('Blog', reverse('blog_post_list')),
        (title, path),
    ])


@registry.function
def seo_problem_list_jsonld(request, problems, title=None, description=None, total=None):
    base = _site_url(request)
    current_url = _absolute(base, request.path)
    page_title = _clean(title or 'Bài tập', 200)
    desc = _clean(description, 300) or 'Danh sách bài tập lập trình trên FPTOJ.'

    elements = []
    try:
        problem_list = list(problems)
    except Exception:
        problem_list = []
    for position, problem in enumerate(problem_list, 1):
        code = getattr(problem, 'code', None)
        if not code:
            continue
        name = _clean(getattr(problem, 'i18n_name', None) or getattr(problem, 'name', code), 150)
        url = _absolute(base, reverse('problem_detail', args=[code]))
        elements.append({
            '@type': 'ListItem',
            'position': position,
            'url': url,
            'name': name,
        })
    item_list = {
        '@type': 'ItemList',
        '@id': current_url + '#problems',
        'name': page_title,
        'numberOfItems': total if total is not None else len(elements),
        'itemListElement': elements,
    }
    page = {
        '@type': 'CollectionPage',
        '@id': current_url + '#webpage',
        'url': current_url,
        'name': page_title + ' - ' + _clean(getattr(settings, 'SITE_NAME', 'FPTOJ'), 50),
        'description': desc,
        'isPartOf': _website_ref(base),
        'inLanguage': getattr(settings, 'LANGUAGE_CODE', 'vi'),
        'mainEntity': item_list,
    }
    return _page_graph(base, [page], [
        ('Trang chủ', '/'),
        ('Bài tập', reverse('problem_list')),
    ])


@registry.function
def seo_contest_list_jsonld(request, current_contests=None, future_contests=None, past_contests=None, description=None):
    base = _site_url(request)
    current_url = _absolute(base, request.path)
    desc = _clean(description, 300) or 'Danh sách các kỳ thi lập trình trên FPTOJ: đang diễn ra, sắp tới và đã kết thúc.'

    contests = []
    seen = set()
    for group in (current_contests or [], future_contests or [], past_contests or []):
        for contest in group:
            key = getattr(contest, 'key', None)
            if not key or key in seen:
                continue
            seen.add(key)
            contests.append(contest)

    elements = []
    for position, contest in enumerate(contests, 1):
        path = reverse('contest_view', args=[contest.key])
        event = {
            '@type': 'Event',
            'name': _clean(getattr(contest, 'name', contest.key), 200),
            'url': _absolute(base, path),
            'eventAttendanceMode': 'https://schema.org/OnlineEventAttendanceMode',
            'location': {'@type': 'VirtualLocation', 'url': _absolute(base, path)},
            'organizer': _organization_ref(base),
        }
        start = getattr(contest, 'start_time', None)
        end = getattr(contest, 'end_time', None)
        if start:
            event['startDate'] = _iso(start)
        if end and getattr(end, 'year', 0) < 2100:
            event['endDate'] = _iso(end)
        elements.append({'@type': 'ListItem', 'position': position, 'item': event})

    page = {
        '@type': 'CollectionPage',
        '@id': current_url + '#webpage',
        'url': current_url,
        'name': 'Kỳ thi - ' + _clean(getattr(settings, 'SITE_NAME', 'FPTOJ'), 50),
        'description': desc,
        'isPartOf': _website_ref(base),
        'inLanguage': getattr(settings, 'LANGUAGE_CODE', 'vi'),
        'mainEntity': {
            '@type': 'ItemList',
            '@id': current_url + '#contests',
            'name': 'Danh sách kỳ thi',
            'itemListElement': elements,
        },
    }
    return _page_graph(base, [page], [
        ('Trang chủ', '/'),
        ('Kỳ thi', reverse('contest_list')),
    ])


@registry.function
def seo_blog_list_jsonld(request, description=None):
    base = _site_url(request)
    url = _absolute(base, reverse('blog_post_list'))
    desc = _clean(description, 300) or (
        f'Tin tức, thông báo và hướng dẫn học thuật toán trên '
        f'{getattr(settings, "SITE_NAME", "FPTOJ")}.'
    )
    node = {
        '@type': 'CollectionPage',
        '@id': url + '#webpage',
        'url': url,
        'name': 'Blog - ' + _clean(getattr(settings, 'SITE_NAME', 'FPTOJ'), 50),
        'description': desc,
        'isPartOf': _website_ref(base),
        'inLanguage': getattr(settings, 'LANGUAGE_CODE', 'vi'),
    }
    return _page_graph(base, [node], [
        ('Trang chủ', '/'),
        ('Blog', reverse('blog_post_list')),
    ])


@registry.function
def seo_user_list_jsonld(request, description=None):
    base = _site_url(request)
    url = _absolute(base, reverse('user_list'))
    desc = _clean(description, 300) or (
        f'Bảng xếp hạng người dùng theo điểm và rating trên '
        f'{getattr(settings, "SITE_NAME", "FPTOJ")}.'
    )
    node = {
        '@type': 'CollectionPage',
        '@id': url + '#webpage',
        'url': url,
        'name': 'Bảng xếp hạng - ' + _clean(getattr(settings, 'SITE_NAME', 'FPTOJ'), 50),
        'description': desc,
        'isPartOf': _website_ref(base),
        'inLanguage': getattr(settings, 'LANGUAGE_CODE', 'vi'),
    }
    return _page_graph(base, [node], [
        ('Trang chủ', '/'),
        ('Người dùng', reverse('user_list')),
    ])


@registry.function
def seo_exam_list_jsonld(request, exams=None, description=None):
    base = _site_url(request)
    path = reverse('quiz_exams_list')
    url = _absolute(base, path)
    desc = _clean(description, 300) or (
        'Thư viện đề thi thử tốt nghiệp THPT môn Tin học với đầy đủ định hướng '
        'Khoa học máy tính (KHMT) và Tin học ứng dụng (THUD), có chấm điểm tự động tức thì.'
    )
    elements = []
    for position, exam in enumerate(exams or [], 1):
        if not isinstance(exam, dict):
            continue
        name = _clean(exam.get('name'), 200)
        if not name:
            continue
        item = {
            '@type': 'LearningResource',
            'name': name,
            'description': _clean(exam.get('snippet'), 250),
            'learningResourceType': 'Practice Exam',
            'inLanguage': getattr(settings, 'LANGUAGE_CODE', 'vi'),
            'provider': _organization_ref(base),
        }
        elements.append({'@type': 'ListItem', 'position': position, 'item': item})

    page = {
        '@type': 'CollectionPage',
        '@id': url + '#webpage',
        'url': url,
        'name': 'Thư viện đề thi Tin học - ' + _clean(getattr(settings, 'SITE_NAME', 'FPTOJ'), 50),
        'description': desc,
        'isPartOf': _website_ref(base),
        'inLanguage': getattr(settings, 'LANGUAGE_CODE', 'vi'),
        'mainEntity': {
            '@type': 'ItemList',
            '@id': url + '#exams',
            'name': 'Thư viện đề thi Tin học',
            'itemListElement': elements,
        },
    }
    return _page_graph(base, [page], [
        ('Trang chủ', '/'),
        ('Luyện thi', reverse('quiz_home')),
        ('Thư viện đề thi', path),
    ])


@registry.function
def seo_home_jsonld(request, description=None):
    base = _site_url(request)
    desc = _clean(description, 300) or (
        'Nền tảng thực hành lập trình, thuật toán và tổ chức các kỳ thi lập trình trực tuyến '
        'dành cho học sinh FPT.'
    )
    node = {
        '@type': 'WebPage',
        '@id': base + '/#webpage',
        'url': base + '/',
        'name': _clean(getattr(settings, 'SITE_LONG_NAME', 'FPTOJ'), 150),
        'description': desc,
        'isPartOf': _website_ref(base),
        'inLanguage': getattr(settings, 'LANGUAGE_CODE', 'vi'),
        'about': {
            '@type': 'Thing',
            'name': 'Lập trình thi đấu và luyện thi Tin học',
        },
    }
    return _page_graph(base, [node], [('Trang chủ', '/')])


@registry.function
def seo_quiz_home_jsonld(request, description=None):
    base = _site_url(request)
    path = reverse('quiz_home')
    url = _absolute(base, path)
    desc = _clean(description, 300) or (
        'Hệ thống luyện thi trắc nghiệm tin học trực tuyến. Luyện tập theo chuyên đề, '
        'kiểm tra kiến thức lập trình và làm đề thi thử tốt nghiệp THPT.'
    )
    node = {
        '@type': 'LearningResource',
        '@id': url + '#learningresource',
        'name': 'Luyện thi trắc nghiệm Tin học & Tốt nghiệp THPT',
        'description': desc,
        'url': url,
        'mainEntityOfPage': {'@type': 'WebPage', '@id': url},
        'isPartOf': _website_ref(base),
        'provider': _organization_ref(base),
        'inLanguage': getattr(settings, 'LANGUAGE_CODE', 'vi'),
        'learningResourceType': 'Practice Quiz',
        'educationalAlignment': {
            '@type': 'AlignmentObject',
            'alignmentType': 'educationalLevel',
            'educationalFramework': 'Kỳ thi Tốt nghiệp THPT',
            'targetName': 'Luyện thi tốt nghiệp THPT môn Tin học',
        },
    }
    return _page_graph(base, [node], [
        ('Trang chủ', '/'),
        ('Luyện thi', path),
    ])


@registry.function
def seo_user_jsonld(request, profile):
    base = _site_url(request)
    username = profile.user.username
    path = reverse('user_page', args=[username])
    url = _absolute(base, path)
    name = _clean(profile.display_name or username, 120)
    desc = _clean(getattr(profile, 'about', ''), 300)
    person = {
        '@type': 'Person',
        '@id': url + '#person',
        'name': name,
        'alternateName': username,
        'url': url,
        'identifier': str(profile.id),
    }
    if desc:
        person['description'] = desc
    profile_page = {
        '@type': 'ProfilePage',
        '@id': url + '#webpage',
        'url': url,
        'name': name + ' - ' + _clean(getattr(settings, 'SITE_NAME', 'FPTOJ'), 50),
        'isPartOf': _website_ref(base),
        'inLanguage': getattr(settings, 'LANGUAGE_CODE', 'vi'),
        'mainEntity': {'@id': person['@id']},
    }
    return _page_graph(base, [profile_page, person], [
        ('Trang chủ', '/'),
        ('Người dùng', reverse('user_list')),
        (name, path),
    ])


@registry.function
def seo_organization_jsonld(request, organization, description=None):
    base = _site_url(request)
    path = organization.get_absolute_url()
    url = _absolute(base, path)
    name = _clean(getattr(organization, 'name', ''), 200)
    desc = _clean(description or getattr(organization, 'about', ''), 300)
    node = {
        '@type': 'Organization',
        '@id': url + '#organization',
        'name': name,
        'alternateName': _clean(getattr(organization, 'short_name', ''), 80),
        'url': url,
        'description': desc,
    }
    if getattr(organization, 'creation_date', None):
        node['foundingDate'] = _iso(organization.creation_date)
    return _page_graph(base, [node], [
        ('Trang chủ', '/'),
        (name, path),
    ])


@registry.function
def seo_flatpage_jsonld(request, flatpage, description=None):
    base = _site_url(request)
    url = _absolute(base, request.path)
    title = _clean(getattr(flatpage, 'title', ''), 200)
    desc = _clean(description or getattr(flatpage, 'content', ''), 300)
    node = {
        '@type': 'WebPage',
        '@id': url + '#webpage',
        'url': url,
        'name': title,
        'description': desc,
        'isPartOf': _website_ref(base),
        'inLanguage': getattr(settings, 'LANGUAGE_CODE', 'vi'),
    }
    return _page_graph(base, [node], [
        ('Trang chủ', '/'),
        (title, request.path),
    ])
