def no_store(get_response):
    """Medical data must never be kept by a browser or a proxy."""
    def middleware(request):
        response = get_response(request)
        response['Cache-Control'] = 'no-store, private'
        response['X-Robots-Tag'] = 'noindex, nofollow'
        return response
    return middleware
