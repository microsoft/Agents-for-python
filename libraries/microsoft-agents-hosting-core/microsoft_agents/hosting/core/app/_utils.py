# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.

import re

from ._type_defs import TextSelector


def _matches_text(select: TextSelector | None = None, text: str | None = None) -> bool:
    """Checks if the given text matches the specified text selector.

    :param select: The text selector to match against. Can be a string, a compiled regex pattern, or a list of these.
    :param text: The text to check. Defaults to an empty string if None is provided.
    :return: True if the text matches the selector, False otherwise.
    """
    if select is None:
        return True

    text = text or ""
    if isinstance(select, list):
        for item in select:
            if isinstance(item, re.Pattern):
                if re.fullmatch(item, text) is not None:
                    return True
            elif text == item:
                return True
        return False

    if isinstance(select, re.Pattern):
        return re.fullmatch(select, text) is not None

    return text == select
