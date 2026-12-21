from django.contrib.auth.models import User
from django.contrib.sitemaps import Sitemap
from django.urls import reverse
from django.utils import timezone

from judge.models import BlogPost, Contest, Organization, Problem, Solution


class ProblemSitemap(Sitemap):
    changefreq = 'weekly'
    priority = 0.8

    def items(self):
        return Problem.get_public_problems().order_by('code').values_list('code', 'date')

    def location(self, obj):
        return reverse('problem_detail', args=[obj[0]])

    def lastmod(self, obj):
        return obj[1]


class UserSitemap(Sitemap):
    changefreq = 'weekly'
    priority = 0.4

    def items(self):
        return User.objects.filter(
            is_active=True,
            profile__is_unlisted=False,
        ).order_by('username').values_list('username', flat=True)

    def location(self, obj):
        return reverse('user_page', args=[obj])


class ContestSitemap(Sitemap):
    changefreq = 'daily'
    priority = 0.7

    def items(self):
        return Contest.objects.filter(
            is_visible=True,
            is_private=False,
            is_organization_private=False,
        ).order_by('key').values_list('key', 'end_time', 'start_time')

    def location(self, obj):
        return reverse('contest_view', args=[obj[0]])

    def lastmod(self, obj):
        return obj[1] or obj[2]


class OrganizationSitemap(Sitemap):
    changefreq = 'weekly'
    priority = 0.5

    def items(self):
        return Organization.objects.order_by('id').values_list('id', 'slug', 'creation_date')

    def location(self, obj):
        return reverse('organization_home', args=[obj[0], obj[1]])

    def lastmod(self, obj):
        return obj[2]


class BlogPostSitemap(Sitemap):
    changefreq = 'weekly'
    priority = 0.7

    def items(self):
        return BlogPost.objects.filter(
            visible=True,
            publish_on__lte=timezone.now(),
        ).order_by('id').values_list('id', 'slug', 'publish_on')

    def location(self, obj):
        return reverse('blog_post', args=[obj[0], obj[1]])

    def lastmod(self, obj):
        return obj[2]


class SolutionSitemap(Sitemap):
    changefreq = 'weekly'
    priority = 0.8

    def items(self):
        return (Solution.objects.filter(
            is_public=True,
            publish_on__lte=timezone.now(),
            problem__in=Problem.get_public_problems(),
        ).order_by('problem__code').values_list('problem__code', 'publish_on'))

    def location(self, obj):
        return reverse('problem_editorial', args=[obj[0]])

    def lastmod(self, obj):
        return obj[1]


class HomePageSitemap(Sitemap):
    priority = 1.0
    changefreq = 'daily'

    def items(self):
        return ['home']

    def location(self, obj):
        return reverse(obj)


class UrlSitemap(Sitemap):
    def __init__(self, pages):
        self.pages = pages

    def items(self):
        return self.pages

    def location(self, obj):
        return obj['location'] if isinstance(obj, dict) else obj

    def priority(self, obj):
        return obj.get('priority', 0.5) if isinstance(obj, dict) else 0.5

    def changefreq(self, obj):
        return obj.get('changefreq', 'daily') if isinstance(obj, dict) else 'daily'


sitemaps = {
    'home': HomePageSitemap,
    'pages': UrlSitemap([
        {'location': '/problems/', 'priority': 0.9, 'changefreq': 'daily'},
        {'location': '/contests/', 'priority': 0.9, 'changefreq': 'daily'},
        {'location': '/quiz/', 'priority': 0.9, 'changefreq': 'daily'},
        {'location': '/quiz/exams/', 'priority': 0.9, 'changefreq': 'daily'},
        {'location': '/users/', 'priority': 0.6, 'changefreq': 'daily'},
        {'location': '/runtimes/', 'priority': 0.5, 'changefreq': 'weekly'},
        {'location': '/status/', 'priority': 0.3, 'changefreq': 'weekly'},
        {'location': '/blog/', 'priority': 0.6, 'changefreq': 'weekly'},
        {'location': '/about/', 'priority': 0.7, 'changefreq': 'monthly'},
        {'location': '/about/faq/', 'priority': 0.6, 'changefreq': 'monthly'},
        {'location': '/about/tos/', 'priority': 0.4, 'changefreq': 'monthly'},
        {'location': '/about/checkers/', 'priority': 0.4, 'changefreq': 'monthly'},
        {'location': '/about/generators/', 'priority': 0.4, 'changefreq': 'monthly'},
        {'location': '/huongdan/', 'priority': 0.7, 'changefreq': 'monthly'},
        {'location': '/huongdan/hocsinh/', 'priority': 0.6, 'changefreq': 'monthly'},
        {'location': '/huongdan/giaovien/', 'priority': 0.6, 'changefreq': 'monthly'},
    ]),
    'problem': ProblemSitemap,
    'solutions': SolutionSitemap,
    'blog': BlogPostSitemap,
    'contest': ContestSitemap,
    'organization': OrganizationSitemap,
    'user': UserSitemap,
}
