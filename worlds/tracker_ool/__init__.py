from BaseClasses import CollectionRule, Entrance
from typing import TYPE_CHECKING, Union
import logging
from MultiServer import mark_raw

from worlds.tracker_addons import register_function
if TYPE_CHECKING:
    from tracker.TrackerClient import TrackerCommandProcessor

logger = logging.getLogger("Client")

original_origin_name:Union[None,str] = None
original_entrance_rules:dict[str,CollectionRule] = {}

def ool_reset(self: "TrackerCommandProcessor"):
    """Reset all out of logic settings"""
    global original_origin_name
    global original_entrance_rules
    if self.ctx.tracker_core.player_id is None:
        logger.error("World not loaded, please connect")
        return
    world = self.ctx.tracker_core.get_current_world()
    if world is None:
        logger.error("World doesn't exist?")
        return
    if original_origin_name is not None:
        world.origin_region_name = original_origin_name
        original_origin_name = None
    for entrance, rule in original_entrance_rules.items():
        world.get_entrance(entrance).access_rule = rule
    original_entrance_rules = {}
    self.ctx.updateTracker()

@mark_raw
def ool_home(self: "TrackerCommandProcessor", argument:str=""):
    """Set the new "Home" Region for logic calculation"""
    global original_origin_name
    if self.ctx.tracker_core.player_id is None:
        logger.error("World not loaded, please connect")
        return
    world = self.ctx.tracker_core.get_current_world()
    if world is None:
        logger.error("World doesn't exist?")
        return
    if argument in world.multiworld.regions.region_cache[world.player]:
        if original_origin_name is None:
            #Only save once
            original_origin_name = world.origin_region_name
        world.origin_region_name = argument
        self.ctx.updateTracker()


@mark_raw
def ool_slip_past(self: "TrackerCommandProcessor", argument:str=""):
    """Replace an entrance rule with True (Nobody has to know)"""
    global original_entrance_rules
    if self.ctx.tracker_core.player_id is None:
        logger.error("World not loaded, please connect")
        return
    world = self.ctx.tracker_core.get_current_world()
    if world is None:
        logger.error("World doesn't exist?")
        return
    if argument in world.multiworld.regions.entrance_cache[world.player]:
        entrance = world.get_entrance(argument)
        if argument not in original_entrance_rules:
            original_entrance_rules[argument] = entrance.access_rule
        entrance.access_rule = Entrance.access_rule #Set to default
        self.ctx.updateTracker()

register_function("ool_reset", ool_reset)
register_function("ool_home", ool_home)
register_function("ool_slip_past", ool_slip_past)