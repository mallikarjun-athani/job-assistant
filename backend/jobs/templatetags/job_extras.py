from django import template

register = template.Library()


@register.filter(name='get_item')
def get_item(dictionary, key):
    """Allow dict lookups with variable keys in Django templates.
    Usage: {{ my_dict|get_item:variable_key }}
    Returns None if the key is not found or the argument is not a dict.
    """
    if not isinstance(dictionary, dict):
        return None
    return dictionary.get(key)
