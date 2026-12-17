from dataclasses import dataclass
from schema import Schema, Optional, Or as schema_or

from Options import PerGameCommonOptions, Range, OptionDict

MAX_LOCS = 100

class NumberOfStolenItems(Range):
    """
    Number of items to attempt to steal from the multiworld
    """
    range_start = 0
    range_end = 100
    display_name = "Number of stolen Items"

class JailLists(OptionDict):
    schema = Schema({
        Optional(str): schema_or(dict[str,int],{})
    })

class WhiteList(JailLists):
    """
    List of Items you *want* to be stolen, format is player_name: {Item Name: quantity}
    If the item/player doesn't exist it'll be ignored
    """
    display_name = "White List"

class BlackList(JailLists):
    
    """
    List of Items you *don't want* to be stolen, format is player_name: {Item Name: quantity}
    If the item/player doesn't exist it'll be ignored
    """
    dispaly_name = "Black List"

@dataclass
class ItemJailOptions(PerGameCommonOptions):
    number_of_stolen_items: NumberOfStolenItems
    white_list: WhiteList
    black_list: BlackList


