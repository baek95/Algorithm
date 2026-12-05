"""
Supabase 로그인 토큰 검증 모듈 (Flask Blueprint)

- GET /auth/me : Authorization: Bearer <access_token> 을 검증하고 사용자 정보를 반환
- 검증 방식
  1) 비대칭 서명 토큰(ES256/RS256): Supabase 공개키(JWKS)로 서명을 직접 검증
  2) 예전 방식 토큰(HS256): Supabase Auth 서버(/auth/v1/user)에 유효한지 물어봄
- secret / service_role 키는 사용하지 않음
"""
import os
from functools import wraps

import jwt
import requests
from flask import Blueprint, g, jsonify, request
from jwt import PyJWKClient

auth_bp = Blueprint('auth', __name__)

# Cloud Run 환경변수에서 읽음 (하드코딩 금지)
SUPABASE_URL = os.environ.get('SUPABASE_URL', '').rstrip('/')
SUPABASE_PUBLISHABLE_KEY = os.environ.get('SUPABASE_PUBLISHABLE_KEY', '')

# 공개키 목록(JWKS) 클라이언트: 한 번 받은 키는 캐시해서 재사용
_jwks_client = (
    PyJWKClient(f'{SUPABASE_URL}/auth/v1/.well-known/jwks.json')
    if SUPABASE_URL else None
)


class AuthError(Exception):
    """토큰이 없거나 잘못되었을 때 (401로 응답)"""


def _verify_with_jwks(token, alg):
    """공개키로 서명·만료·발급자·대상을 직접 검증"""
    signing_key = _jwks_client.get_signing_key_from_jwt(token)
    claims = jwt.decode(
        token,
        signing_key.key,
        algorithms=[alg],
        audience='authenticated',
        issuer=f'{SUPABASE_URL}/auth/v1',
    )
    return {'id': claims.get('sub'), 'email': claims.get('email')}


def _verify_with_auth_server(token):
    """Supabase Auth 서버에 토큰 유효성을 물어봄 (HS256 예전 방식 토큰용)"""
    res = requests.get(
        f'{SUPABASE_URL}/auth/v1/user',
        headers={
            'apikey': SUPABASE_PUBLISHABLE_KEY,
            'Authorization': f'Bearer {token}',
        },
        timeout=5,
    )
    if res.status_code != 200:
        raise AuthError('유효하지 않거나 만료된 토큰입니다.')
    user = res.json()
    return {'id': user.get('id'), 'email': user.get('email')}


def verify_token(token):
    """토큰을 검증하고 (사용자 정보, 검증 방식)을 반환"""
    try:
        alg = jwt.get_unverified_header(token).get('alg')
    except jwt.PyJWTError:
        raise AuthError('토큰 형식이 올바르지 않습니다.')

    if alg in ('ES256', 'RS256'):
        try:
            return _verify_with_jwks(token, alg), 'jwks'
        except jwt.ExpiredSignatureError:
            raise AuthError('토큰이 만료되었습니다.')
        except jwt.PyJWTError as e:
            raise AuthError(f'토큰 검증 실패: {e}')

    return _verify_with_auth_server(token), 'auth_server'


def login_required(view_func):
    """
    로그인한 사용자만 접근 가능하게 만드는 데코레이터
    사용법: @app.route(...) 바로 아래에 @login_required 를 붙인다
    검증에 성공하면 g.user 에 사용자 정보(id, email)를 넣어준다
    """
    @wraps(view_func)
    def wrapper(*args, **kwargs):
        if not SUPABASE_URL or not SUPABASE_PUBLISHABLE_KEY:
            return jsonify({
                'status': 'error',
                'message': '서버 환경변수(SUPABASE_URL, SUPABASE_PUBLISHABLE_KEY)가 설정되지 않았습니다.'
            }), 500

        auth_header = request.headers.get('Authorization', '')
        if not auth_header.startswith('Bearer '):
            return jsonify({'status': 'error', 'message': '로그인이 필요합니다. (토큰 없음)'}), 401

        try:
            user, _ = verify_token(auth_header[len('Bearer '):].strip())
        except AuthError as e:
            return jsonify({'status': 'error', 'message': str(e)}), 401
        except requests.RequestException as e:
            return jsonify({'status': 'error', 'message': f'Supabase 연결 오류: {e}'}), 502

        g.user = user
        return view_func(*args, **kwargs)
    return wrapper


@auth_bp.route('/auth/me', methods=['GET'])
def me():
    """로그인 토큰 확인용 보호 API"""
    if not SUPABASE_URL or not SUPABASE_PUBLISHABLE_KEY:
        return jsonify({
            'status': 'error',
            'message': '서버 환경변수(SUPABASE_URL, SUPABASE_PUBLISHABLE_KEY)가 설정되지 않았습니다.'
        }), 500

    auth_header = request.headers.get('Authorization', '')
    if not auth_header.startswith('Bearer '):
        return jsonify({
            'status': 'error',
            'message': 'Authorization: Bearer 토큰이 없습니다.'
        }), 401

    token = auth_header[len('Bearer '):].strip()
    try:
        user, verified_by = verify_token(token)
    except AuthError as e:
        return jsonify({'status': 'error', 'message': str(e)}), 401
    except requests.RequestException as e:
        return jsonify({'status': 'error', 'message': f'Supabase 연결 오류: {e}'}), 502

    return jsonify({
        'status': 'success',
        'user': user,
        'verified_by': verified_by,
    }), 200
