from flask import Blueprint, render_template, redirect, url_for, flash, request
from flask_login import login_user, logout_user, login_required, current_user
from functools import wraps
import html
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus, urlencode
from urllib.request import Request, urlopen
from app import db
from app.models import User, BlogPost
from app.forms import RegistrationForm, LoginForm, BlogPostForm
from app.scanner_service import scanner_service

auth_bp = Blueprint('auth', __name__, url_prefix='/auth')
main_bp = Blueprint('main', __name__)


def _render_markdown_basic(markdown_text: str) -> str:
    """Render a constrained subset of Markdown into safe HTML."""
    text = (markdown_text or '').replace('\r\n', '\n').strip()
    if not text:
        return '<p>No content available.</p>'

    safe_text = html.escape(text)
    lines = safe_text.split('\n')

    output = []
    in_ul = False
    in_ol = False
    paragraph_lines = []

    def inline_format(value: str) -> str:
        value = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', value)
        value = re.sub(r'\*(.+?)\*', r'<em>\1</em>', value)
        return value

    def flush_paragraph() -> None:
        nonlocal paragraph_lines
        if not paragraph_lines:
            return
        paragraph = ' '.join(paragraph_lines).strip()
        paragraph = inline_format(paragraph)
        output.append(f'<p>{paragraph}</p>')
        paragraph_lines = []

    for raw in lines:
        line = raw.strip()

        if not line:
            flush_paragraph()
            if in_ul:
                output.append('</ul>')
                in_ul = False
            if in_ol:
                output.append('</ol>')
                in_ol = False
            continue

        if line.startswith('### '):
            flush_paragraph()
            if in_ul:
                output.append('</ul>')
                in_ul = False
            if in_ol:
                output.append('</ol>')
                in_ol = False
            output.append(f'<h3>{inline_format(line[4:])}</h3>')
            continue

        if line.startswith('## '):
            flush_paragraph()
            if in_ul:
                output.append('</ul>')
                in_ul = False
            if in_ol:
                output.append('</ol>')
                in_ol = False
            output.append(f'<h2>{inline_format(line[3:])}</h2>')
            continue

        if line.startswith('# '):
            flush_paragraph()
            if in_ul:
                output.append('</ul>')
                in_ul = False
            if in_ol:
                output.append('</ol>')
                in_ol = False
            output.append(f'<h1>{inline_format(line[2:])}</h1>')
            continue

        if line.startswith('- '):
            flush_paragraph()
            if in_ol:
                output.append('</ol>')
                in_ol = False
            if not in_ul:
                output.append('<ul>')
                in_ul = True
            output.append(f'<li>{inline_format(line[2:])}</li>')
            continue

        if re.match(r'^\d+\.\s+', line):
            flush_paragraph()
            if in_ul:
                output.append('</ul>')
                in_ul = False
            if not in_ol:
                output.append('<ol>')
                in_ol = True
            item_text = re.sub(r'^\d+\.\s+', '', line)
            output.append(f'<li>{inline_format(item_text)}</li>')
            continue

        paragraph_lines.append(line)

    flush_paragraph()
    if in_ul:
        output.append('</ul>')
    if in_ol:
        output.append('</ol>')

    return '\n'.join(output)


def _extract_context_terms(title: str, excerpt: str, content: str, category: str) -> list[str]:
    seed_text = f"{title} {excerpt} {category}"
    top_block = (content or '').split('\n')[:25]
    seed_text = f"{seed_text} {' '.join(top_block)}".lower()
    words = re.findall(r'[a-z]{4,}', seed_text)

    stop_words = {
        'this', 'that', 'with', 'from', 'have', 'your', 'into', 'about', 'they',
        'their', 'there', 'which', 'would', 'could', 'should', 'while', 'where',
        'market', 'markets', 'trade', 'trading', 'strategy', 'strategies',
        'article', 'guide', 'introduction', 'conclusion', 'read', 'time',
    }

    terms = []
    for word in words:
        if word in stop_words:
            continue
        if word not in terms:
            terms.append(word)
        if len(terms) >= 8:
            break

    return terms


def _find_free_image_for_post(title: str, category: str, excerpt: str, content: str) -> dict:
    """Fetch a context-relevant free image from Wikimedia Commons, then fallback to contextual Unsplash Source."""
    terms = _extract_context_terms(title, excerpt, content, category)
    query_variants = [
        f'{title} {category}',
        f'{category} ' + ' '.join(terms[:4]),
        ' '.join(terms[:6]) or f'{category} finance',
    ]

    best_candidate = None
    best_score = -1
    accepted_extensions = ('.jpg', '.jpeg', '.png', '.webp')

    for query in query_variants:
        params = {
            'action': 'query',
            'format': 'json',
            'generator': 'search',
            'gsrsearch': query,
            'gsrnamespace': 6,
            'gsrlimit': 8,
            'prop': 'imageinfo',
            'iiprop': 'url|extmetadata',
        }
        url = f'https://commons.wikimedia.org/w/api.php?{urlencode(params)}'
        req = Request(url, headers={'User-Agent': 'TradingScannerApp/1.0'})

        try:
            with urlopen(req, timeout=12) as response:
                data = json.loads(response.read().decode('utf-8'))
        except Exception:
            continue

        pages = (data.get('query') or {}).get('pages') or {}
        for _, page in pages.items():
            image_info = (page.get('imageinfo') or [{}])[0]
            image_url = (image_info.get('url') or '').strip()
            if not image_url:
                continue
            if not image_url.lower().endswith(accepted_extensions):
                continue

            description_html = ((image_info.get('extmetadata') or {}).get('ImageDescription') or {}).get('value') or ''
            description_text = re.sub(r'<[^>]+>', ' ', description_html).lower()
            title_text = ((page.get('title') or '').replace('File:', '')).lower()
            haystack = f'{title_text} {description_text}'

            score = 0
            for term in terms:
                if term in haystack:
                    score += 1
            if category.lower() in haystack:
                score += 2
            if title.lower() in haystack:
                score += 3
            if score <= 0:
                continue

            source_title = (page.get('title') or '').replace('File:', '')
            source_url = f"https://commons.wikimedia.org/wiki/{(page.get('title') or '').replace(' ', '_')}"
            candidate = {
                'url': image_url,
                'source': f'Wikimedia Commons: {source_title}',
                'source_url': source_url,
            }

            if score > best_score:
                best_score = score
                best_candidate = candidate

    if best_candidate:
        return best_candidate

    fallback_query = quote_plus(' '.join([category] + terms[:3]) or title)
    return {
        'url': f'https://loremflickr.com/1200/600/{fallback_query}/all',
        'source': 'Context fallback (LoremFlickr)',
        'source_url': 'https://loremflickr.com/',
    }

# Admin-only decorator
def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated or not current_user.is_admin:
            flash('You do not have access to this page.', 'error')
            return redirect(url_for('main.index'))
        return f(*args, **kwargs)
    return decorated_function


def _extract_json_object(raw_text: str) -> dict | None:
    text = (raw_text or '').strip()
    if not text:
        return None

    # Common case: model returns JSON in markdown fences.
    if text.startswith('```'):
        first_newline = text.find('\n')
        if first_newline != -1:
            text = text[first_newline + 1:]
        if text.endswith('```'):
            text = text[:-3]
        text = text.strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start = text.find('{')
        end = text.rfind('}')
        if start == -1 or end == -1 or end <= start:
            return None
        try:
            return json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            return None


def _generate_blog_with_llm(topic: str, category: str, tone: str, target_words: int, author_name: str = '') -> dict:
    api_key = (os.getenv('BLOG_LLM_API_KEY') or os.getenv('OPENAI_API_KEY') or '').strip()
    base_url = (os.getenv('BLOG_LLM_BASE_URL') or 'https://api.openai.com/v1').strip().rstrip('/')
    model = (os.getenv('BLOG_LLM_MODEL') or 'gpt-4o-mini').strip()

    if not api_key:
        return {'success': False, 'error': 'Missing BLOG_LLM_API_KEY or OPENAI_API_KEY'}

    valid_categories = ['Trading', 'Analysis', 'Tips', 'Market', 'Education']

    system_prompt = (
        'You are an expert trading-content writer. '
        'Return valid JSON only with keys: topic, category, title, excerpt, content, read_time. '
        'Do not include markdown code fences or extra keys.'
    )

    normalized_topic = topic.strip()
    normalized_category = category.strip()

    if normalized_topic:
        topic_line = f'Topic: {normalized_topic} (use this topic exactly)\\n'
    else:
        topic_line = 'Topic: Choose a timely, practical trading topic for retail traders.\\n'

    if normalized_category and normalized_category.lower() != 'auto':
        category_line = f'Category: {normalized_category} (use this category)\\n'
    else:
        category_line = f'Category: Choose one from [{", ".join(valid_categories)}].\\n'

    author_line = f'Author name: {author_name.strip() or "Unknown"}\\n'

    user_prompt = (
        'Create a complete blog post for a trading website.\\n'
        f'{topic_line}'
        f'{category_line}'
        f'{author_line}'
        f'Tone: {tone}\\n'
        f'Target words: {target_words}\\n\\n'
        'Rules:\\n'
        '- topic: concise topic line (6-90 chars)\\n'
        '- category: one of the allowed categories above\\n'
        '- title: 8-14 words\\n'
        '- excerpt: 30-70 words\\n'
        '- content: include an intro, at least 3 section headings, actionable bullets, and a clear conclusion\\n'
        '- read_time: integer minutes estimate\\n'
    )

    payload = {
        'model': model,
        'temperature': 0.7,
        'messages': [
            {'role': 'system', 'content': system_prompt},
            {'role': 'user', 'content': user_prompt},
        ],
    }

    req = Request(
        f'{base_url}/chat/completions',
        data=json.dumps(payload).encode('utf-8'),
        headers={
            'Authorization': f'Bearer {api_key}',
            'Content-Type': 'application/json',
        },
        method='POST',
    )

    try:
        with urlopen(req, timeout=40) as response:
            body = json.loads(response.read().decode('utf-8'))
    except HTTPError as error:
        message = 'LLM request failed'
        try:
            details = json.loads(error.read().decode('utf-8'))
            message = (
                details.get('error', {}).get('message')
                or details.get('message')
                or details.get('errorMessage')
                or message
            )
        except Exception:
            pass
        return {'success': False, 'error': message}
    except (URLError, TimeoutError, ValueError):
        return {'success': False, 'error': 'Unable to reach LLM provider'}

    content = (
        body.get('choices', [{}])[0]
        .get('message', {})
        .get('content', '')
    )
    parsed = _extract_json_object(content)
    if not parsed:
        return {'success': False, 'error': 'LLM response was not valid JSON'}

    generated_topic = (parsed.get('topic') or normalized_topic).strip()
    generated_category = (parsed.get('category') or normalized_category or 'Trading').strip()
    title = (parsed.get('title') or '').strip()
    excerpt = (parsed.get('excerpt') or '').strip()
    article = (parsed.get('content') or '').strip()

    try:
        read_time = int(parsed.get('read_time') or 5)
    except (TypeError, ValueError):
        read_time = 5

    if generated_category not in valid_categories:
        generated_category = 'Trading'

    if not generated_topic or not generated_category or not title or not excerpt or not article:
        return {'success': False, 'error': 'LLM response missing required fields'}

    return {
        'success': True,
        'topic': generated_topic[:90],
        'category': generated_category[:60],
        'title': title[:255],
        'excerpt': excerpt[:500],
        'content': article,
        'read_time': max(1, min(read_time, 60)),
    }

@auth_bp.route('/register', methods=['GET', 'POST'])
def register():
    if current_user.is_authenticated:
        return redirect(url_for('main.dashboard'))
    
    form = RegistrationForm()
    if form.validate_on_submit():
        user = User(username=form.username.data, email=form.email.data)
        user.set_password(form.password.data)
        db.session.add(user)
        db.session.commit()
        flash('Registration successful! You can now login.', 'success')
        return redirect(url_for('auth.login'))
    
    return render_template('register.html', form=form)

@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('main.dashboard'))
    
    form = LoginForm()
    if form.validate_on_submit():
        user = User.query.filter_by(email=form.email.data).first()
        if user and user.check_password(form.password.data):
            login_user(user)
            next_page = request.args.get('next')
            return redirect(next_page) if next_page else redirect(url_for('main.dashboard'))
        else:
            flash('Invalid email or password', 'error')
    
    return render_template('login.html', form=form)

@auth_bp.route('/logout')
@login_required
def logout():
    logout_user()
    flash('You have been logged out.', 'info')
    return redirect(url_for('auth.login'))

@main_bp.route('/')
def index():
    return render_template('home.html')

@main_bp.route('/dashboard')
@login_required
def dashboard():
    return render_template('dashboard.html')

@main_bp.route('/about')
def about():
    return render_template('about.html')

@main_bp.route('/blog')
def blog():
    page = request.args.get('page', 1, type=int)
    category = request.args.get('category', None)
    
    # Query based on category filter
    if category:
        posts = BlogPost.query.filter_by(category=category).order_by(BlogPost.created_at.desc()).paginate(page=page, per_page=6)
    else:
        posts = BlogPost.query.order_by(BlogPost.created_at.desc()).paginate(page=page, per_page=6)
    
    # Get featured post (only show if not filtering by category)
    featured_post = None
    if not category:
        featured_post = BlogPost.query.filter_by(featured=True).order_by(BlogPost.created_at.desc()).first()
    
    return render_template('blog.html', posts=posts, featured_post=featured_post, category=category)


@main_bp.route('/blog/<int:id>')
def blog_post(id):
    post = BlogPost.query.get_or_404(id)
    content_html = _render_markdown_basic(post.content)
    image_info = _find_free_image_for_post(post.title, post.category, post.excerpt, post.content)
    return render_template(
        'blog_post.html',
        post=post,
        content_html=content_html,
        image_url=image_info.get('url'),
        image_source=image_info.get('source'),
        image_source_url=image_info.get('source_url'),
    )

# Admin Routes
@main_bp.route('/admin')
@login_required
@admin_required
def admin_dashboard():
    posts = BlogPost.query.order_by(BlogPost.created_at.desc()).all()
    return render_template('admin/dashboard.html', posts=posts)

@main_bp.route('/admin/blog/add', methods=['GET', 'POST'])
@login_required
@admin_required
def add_blog_post():
    form = BlogPostForm()
    if form.validate_on_submit():
        post = BlogPost(
            title=form.title.data,
            category=form.category.data,
            author=form.author.data,
            content=form.content.data,
            excerpt=form.excerpt.data,
            read_time=form.read_time.data,
            featured=form.featured.data
        )
        db.session.add(post)
        db.session.commit()
        flash('Blog post created successfully!', 'success')
        return redirect(url_for('main.admin_dashboard'))
    return render_template('admin/blog_form.html', form=form, title='Add New Blog Post')


@main_bp.route('/api/admin/blog/generate', methods=['POST'])
@login_required
@admin_required
def generate_blog_post():
    payload = request.get_json(silent=True) or {}
    topic = (payload.get('topic') or '').strip()
    category = (payload.get('category') or 'auto').strip()
    tone = (payload.get('tone') or 'professional').strip()
    author_name = (payload.get('author') or '').strip()
    auto_topic = bool(payload.get('auto_topic'))
    try:
        target_words = int(payload.get('target_words') or 900)
    except (TypeError, ValueError):
        target_words = 900

    if not author_name:
        return {'success': False, 'error': 'Author name is required'}, 400

    if not auto_topic and len(topic) < 6:
        return {'success': False, 'error': 'Topic must be at least 6 characters'}, 400

    if auto_topic:
        topic = ''
        category = 'auto'

    result = _generate_blog_with_llm(
        topic=topic,
        category=category,
        tone=tone,
        target_words=max(300, min(target_words, 2500)),
        author_name=author_name,
    )
    return (result, 200) if result.get('success') else (result, 400)

@main_bp.route('/admin/blog/<int:id>/edit', methods=['GET', 'POST'])
@login_required
@admin_required
def edit_blog_post(id):
    post = BlogPost.query.get_or_404(id)
    form = BlogPostForm()
    if form.validate_on_submit():
        post.title = form.title.data
        post.category = form.category.data
        post.author = form.author.data
        post.content = form.content.data
        post.excerpt = form.excerpt.data
        post.read_time = form.read_time.data
        post.featured = form.featured.data
        db.session.commit()
        flash('Blog post updated successfully!', 'success')
        return redirect(url_for('main.admin_dashboard'))
    elif request.method == 'GET':
        form.title.data = post.title
        form.category.data = post.category
        form.author.data = post.author
        form.content.data = post.content
        form.excerpt.data = post.excerpt
        form.read_time.data = post.read_time
        form.featured.data = post.featured
    return render_template('admin/blog_form.html', form=form, title='Edit Blog Post', post=post)

@main_bp.route('/admin/blog/<int:id>/delete', methods=['POST'])
@login_required
@admin_required
def delete_blog_post(id):
    post = BlogPost.query.get_or_404(id)
    db.session.delete(post)
    db.session.commit()
    flash('Blog post deleted successfully!', 'success')
    return redirect(url_for('main.admin_dashboard'))

@main_bp.route('/contact', methods=['GET', 'POST'])
def contact():
    if request.method == 'POST':
        # Handle contact form submission
        flash('Thank you for your message! We will get back to you soon.', 'success')
        return redirect(url_for('main.contact'))
    return render_template('contact.html')

@main_bp.route('/api/scanner')
@login_required
def get_scanner_data():
    return scanner_service.get_snapshot()


@main_bp.route('/api/scanner/<symbol>/view')
@login_required
def get_scanner_symbol_view(symbol):
    payload = scanner_service.get_symbol_view(symbol)
    if not payload.get('success'):
        return payload, 400
    return payload


@main_bp.route('/api/view/<symbol>')
@login_required
def get_symbol_view(symbol):
    payload = scanner_service.get_symbol_view(symbol)
    if not payload.get('success'):
        return payload, 400
    return payload


@main_bp.route('/api/trade/execute', methods=['POST'])
@login_required
def execute_trade():
    payload = request.get_json(silent=True) or {}

    instrument = (payload.get('instrument') or '').strip().upper()
    direction = (payload.get('direction') or '').strip().upper()
    take_profit = payload.get('take_profit')
    stop_loss = payload.get('stop_loss')
    units = payload.get('units')
    size_mode = (payload.get('size_mode') or 'units').strip().lower()
    lot_size = payload.get('lot_size')
    allow_fallback_override = bool(payload.get('allow_fallback_override'))
    credential_mode = (payload.get('credential_mode') or 'saved').strip().lower()
    manual_api_token = (payload.get('oanda_api_token') or '').strip()
    manual_account_id = (payload.get('oanda_account_id') or '').strip()
    manual_env = (payload.get('oanda_env') or 'practice').strip().lower()
    save_credentials = bool(payload.get('save_credentials'))

    try:
        units = int(units) if units is not None else None
    except (TypeError, ValueError):
        return {'success': False, 'error': 'Invalid units value'}, 400

    try:
        lot_size = float(lot_size) if lot_size is not None else None
    except (TypeError, ValueError):
        return {'success': False, 'error': 'Invalid lot size value'}, 400

    if size_mode not in ('units', 'lots'):
        return {'success': False, 'error': "size_mode must be 'units' or 'lots'"}, 400

    if size_mode == 'lots':
        if lot_size is None:
            return {'success': False, 'error': 'lot_size is required when size_mode is lots'}, 400
        if lot_size <= 0:
            return {'success': False, 'error': 'lot_size must be greater than zero'}, 400
        units = int(round(lot_size * 100000))
        if units <= 0:
            return {'success': False, 'error': 'Computed units from lot_size must be at least 1'}, 400
    elif units is not None and units <= 0:
        return {'success': False, 'error': 'units must be greater than zero'}, 400

    try:
        take_profit = float(take_profit) if take_profit is not None else None
        stop_loss = float(stop_loss) if stop_loss is not None else None
    except (TypeError, ValueError):
        return {'success': False, 'error': 'Invalid TP/SL values'}, 400

    # Resolve credentials source (saved vs manual entry)
    oanda_token = None
    oanda_account_id = None
    oanda_env = None

    if credential_mode == 'manual':
        if not manual_api_token or not manual_account_id:
            return {'success': False, 'error': 'Manual OANDA credentials are required'}, 400
        oanda_token = manual_api_token
        oanda_account_id = manual_account_id
        oanda_env = 'live' if manual_env == 'live' else 'practice'

        if save_credentials:
            current_user.set_oanda_credentials(oanda_token, oanda_account_id, oanda_env)
            db.session.commit()
    else:
        saved = current_user.get_oanda_credentials()
        if not saved:
            return {'success': False, 'error': 'No saved OANDA credentials found'}, 400
        oanda_token, oanda_account_id, oanda_env = saved

    result = scanner_service.execute_trade(
        instrument=instrument,
        direction=direction,
        take_profit=take_profit,
        stop_loss=stop_loss,
        units=units,
        oanda_token=oanda_token,
        oanda_account_id=oanda_account_id,
        oanda_env=oanda_env,
        allow_fallback_override=allow_fallback_override,
    )

    return (result, 200) if result.get('success') else (result, 400)


@main_bp.route('/api/trade/<trade_id>/close', methods=['POST'])
@login_required
def close_trade(trade_id):
    payload = request.get_json(silent=True) or {}
    credential_mode = (payload.get('credential_mode') or 'saved').strip().lower()
    manual_api_token = (payload.get('oanda_api_token') or '').strip()
    manual_account_id = (payload.get('oanda_account_id') or '').strip()
    manual_env = (payload.get('oanda_env') or 'practice').strip().lower()
    save_credentials = bool(payload.get('save_credentials'))

    oanda_token = None
    oanda_account_id = None
    oanda_env = None

    if credential_mode == 'manual':
        if not manual_api_token or not manual_account_id:
            return {'success': False, 'error': 'Manual OANDA credentials are required'}, 400
        oanda_token = manual_api_token
        oanda_account_id = manual_account_id
        oanda_env = 'live' if manual_env == 'live' else 'practice'

        if save_credentials:
            current_user.set_oanda_credentials(oanda_token, oanda_account_id, oanda_env)
            db.session.commit()
    else:
        saved = current_user.get_oanda_credentials()
        if not saved:
            return {'success': False, 'error': 'No saved OANDA credentials found'}, 400
        oanda_token, oanda_account_id, oanda_env = saved

    result = scanner_service.close_trade(
        trade_id=trade_id,
        oanda_token=oanda_token,
        oanda_account_id=oanda_account_id,
        oanda_env=oanda_env,
    )
    return (result, 200) if result.get('success') else (result, 400)


@main_bp.route('/api/trade/<trade_id>/orders', methods=['POST'])
@login_required
def update_trade_orders(trade_id):
    payload = request.get_json(silent=True) or {}
    instrument = (payload.get('instrument') or '').strip().upper()
    take_profit = payload.get('take_profit')
    stop_loss = payload.get('stop_loss')
    credential_mode = (payload.get('credential_mode') or 'saved').strip().lower()
    manual_api_token = (payload.get('oanda_api_token') or '').strip()
    manual_account_id = (payload.get('oanda_account_id') or '').strip()
    manual_env = (payload.get('oanda_env') or 'practice').strip().lower()
    save_credentials = bool(payload.get('save_credentials'))

    try:
        take_profit = float(take_profit) if take_profit not in (None, '', 'N/A') else None
        stop_loss = float(stop_loss) if stop_loss not in (None, '', 'N/A') else None
    except (TypeError, ValueError):
        return {'success': False, 'error': 'Invalid TP/SL values'}, 400

    if take_profit is None and stop_loss is None:
        return {'success': False, 'error': 'Provide at least one value for TP or SL'}, 400

    oanda_token = None
    oanda_account_id = None
    oanda_env = None

    if credential_mode == 'manual':
        if not manual_api_token or not manual_account_id:
            return {'success': False, 'error': 'Manual OANDA credentials are required'}, 400
        oanda_token = manual_api_token
        oanda_account_id = manual_account_id
        oanda_env = 'live' if manual_env == 'live' else 'practice'

        if save_credentials:
            current_user.set_oanda_credentials(oanda_token, oanda_account_id, oanda_env)
            db.session.commit()
    else:
        saved = current_user.get_oanda_credentials()
        if not saved:
            return {'success': False, 'error': 'No saved OANDA credentials found'}, 400
        oanda_token, oanda_account_id, oanda_env = saved

    result = scanner_service.update_trade_orders(
        trade_id=trade_id,
        instrument=instrument,
        take_profit=take_profit,
        stop_loss=stop_loss,
        oanda_token=oanda_token,
        oanda_account_id=oanda_account_id,
        oanda_env=oanda_env,
    )
    return (result, 200) if result.get('success') else (result, 400)


@main_bp.route('/api/account/credentials/status')
@login_required
def get_oanda_credentials_status():
    has_saved = current_user.has_saved_oanda_credentials()
    return {
        'success': True,
        'has_saved_credentials': has_saved,
        'account_id_masked': current_user.masked_oanda_account_id() if has_saved else None,
        'environment': current_user.oanda_env if has_saved else None,
    }


@main_bp.route('/api/account/credentials', methods=['POST'])
@login_required
def save_oanda_credentials():
    payload = request.get_json(silent=True) or {}
    api_token = (payload.get('oanda_api_token') or '').strip()
    account_id = (payload.get('oanda_account_id') or '').strip()
    env = (payload.get('oanda_env') or 'practice').strip().lower()

    if not api_token or not account_id:
        return {'success': False, 'error': 'API token and account ID are required'}, 400

    current_user.set_oanda_credentials(api_token, account_id, env)
    db.session.commit()
    return {'success': True, 'message': 'Credentials saved'}


@main_bp.route('/api/account/credentials', methods=['DELETE'])
@login_required
def clear_oanda_credentials():
    current_user.clear_oanda_credentials()
    db.session.commit()
    return {'success': True, 'message': 'Credentials cleared'}


@main_bp.route('/api/account/profile', methods=['POST'])
@login_required
def get_account_profile():
    payload = request.get_json(silent=True) or {}
    credential_mode = (payload.get('credential_mode') or 'saved').strip().lower()
    manual_api_token = (payload.get('oanda_api_token') or '').strip()
    manual_account_id = (payload.get('oanda_account_id') or '').strip()
    manual_env = (payload.get('oanda_env') or 'practice').strip().lower()
    save_credentials = bool(payload.get('save_credentials'))

    oanda_token = None
    oanda_account_id = None
    oanda_env = None

    if credential_mode == 'manual':
        if not manual_api_token or not manual_account_id:
            return {'success': False, 'error': 'Manual OANDA credentials are required'}, 400
        oanda_token = manual_api_token
        oanda_account_id = manual_account_id
        oanda_env = 'live' if manual_env == 'live' else 'practice'

        if save_credentials:
            current_user.set_oanda_credentials(oanda_token, oanda_account_id, oanda_env)
            db.session.commit()
    else:
        saved = current_user.get_oanda_credentials()
        if not saved:
            return {'success': False, 'error': 'No saved OANDA credentials found'}, 400
        oanda_token, oanda_account_id, oanda_env = saved

    result = scanner_service.get_account_profile(
        oanda_token=oanda_token,
        oanda_account_id=oanda_account_id,
        oanda_env=oanda_env,
    )
    return (result, 200) if result.get('success') else (result, 400)
