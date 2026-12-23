import asyncio
import logging
import traceback
from collections.abc import Callable
from CommonClient import CommonContext, get_base_parser, server_loop, ClientCommandProcessor, handle_url_arg
import os
import sys
from typing import Union, TYPE_CHECKING


from BaseClasses import CollectionState, Location, LocationProgressType, Entrance
from Utils import __version__, async_start, open_filename, persistent_load, persistent_store
import Utils
from worlds import AutoWorld
from . import ItemLayoutSection, TrackerWorld, UTMapTabData, CurrentTrackerState, UT_VERSION
from .TrackerCore import TrackerCore
from collections import Counter, defaultdict
from MultiServer import mark_raw
from NetUtils import NetworkItem, JSONMessagePart

try:
    from Utils import gui_enabled
except ImportError:
    gui_enabled = not sys.stdout or "--nogui" not in sys.argv #if we fail to find, just guess it ourselves

from Generate import main as GMain, mystery_argparse

if TYPE_CHECKING:
    from kvui import GameManager

if not sys.stdout:  # to make sure sm varia's "i'm working" dots don't break UT in frozen
    sys.stdout = open(os.devnull, 'w', encoding="utf-8")  # from https://stackoverflow.com/a/6735958

logger = logging.getLogger("Client")

DEBUG = False
ITEMS_HANDLING = 0b111
UT_MAP_TAB_KEY = "UT_MAP"

def get_ut_color(color: str)->str:
    if not gui_enabled:
        return "DD00FF"
    if not hasattr(get_ut_color,"utTextColor"):
        from kvui import Widget
        from typing import ClassVar
        from kivy.properties import StringProperty
        class UTTextColor(Widget):
            in_logic: ClassVar[str] = StringProperty("")
            glitched: ClassVar[str] = StringProperty("")
            out_of_logic: ClassVar[str] = StringProperty("")
            collected: ClassVar[str] = StringProperty("")
            in_logic_glitched: ClassVar[str] = StringProperty("")
            out_of_logic_glitched: ClassVar[str] = StringProperty("")
            mixed_logic: ClassVar[str] = StringProperty("")
            collected_light: ClassVar[str] = StringProperty("")
            hinted: ClassVar[str] = StringProperty("")
            hinted_in_logic: ClassVar[str] = StringProperty("")
            hinted_out_of_logic: ClassVar[str] = StringProperty("")
            hinted_glitched: ClassVar[str] = StringProperty("")
            excluded: ClassVar[str] = StringProperty("")
            excluded_glitched: ClassVar[str] = StringProperty("")
            unconnected: ClassVar[str] = StringProperty("")
            error: ClassVar[str] = StringProperty("")
            default: ClassVar[str] = StringProperty("")
            ut_status: ClassVar[str] = StringProperty("")
        get_ut_color.utTextColor = UTTextColor()
    return str(getattr(get_ut_color.utTextColor,color,"DD00FF"))

class TrackerCommandProcessor(ClientCommandProcessor):
    ctx: "TrackerGameContext"

    def __init__(self, ctx: CommonContext):
        super().__init__(ctx)
        try:
            from worlds.tracker_addons import UT_FUNCTIONS
            from functools import update_wrapper
            for name, function in UT_FUNCTIONS.items():
                if name not in self.commands:
                    function.__doc__ = f"Provided by : {function.__module__}\n{function.__doc__}"
                    def temp_lambda(function:Callable=function):
                        def inner(*args, **kwargs):
                            if self.ctx.stored_data and self.ctx.stored_data.get("_read_race_mode",False):
                                logger.info(f"{function.__name__} is disabled during Race Mode")
                                return
                            else:
                                return function(*args,**kwargs)
                        return inner
                    new_function = temp_lambda(function)
                    update_wrapper(new_function,function)
                    self.commands[name] = new_function
        except ImportError as e:
            pass #just ignore it if it doesn't work, it's fine

    def get_help_text(self) -> str:
        sReturn = super().get_help_text() #get the normal response
        new_text = self.ctx.get_help_text()
        if new_text:
            sReturn += "\n\n"+new_text
        try:
            from worlds.tracker_addons import ADDONS_ERRORS
            if ADDONS_ERRORS:
                sReturn += "\n\nErrors:"
            for error in ADDONS_ERRORS:
                sReturn += "\n"
                sReturn += error
        except ImportError:
            pass

        return sReturn

    @mark_raw
    def _cmd_inventory(self, filter_text: str = ""):
        """Print the list of current items in the inventory"""
        logger.info("Current Inventory:")
        currentState = self.ctx.updateTracker()
        for item, count in sorted(currentState.all_items.items()):
            if filter_text in item:
                logger.info(str(count) + "x: " + item)

    @mark_raw
    def _cmd_prog_inventory(self, filter_text: str = ""):
        """Print the list of current progression items in the inventory"""
        logger.info("Current Inventory:")
        currentState = self.ctx.updateTracker()
        for item, count in sorted(currentState.prog_items.items()):
            if filter_text in item:
                logger.info(str(count) + "x: " + item)

    if not gui_enabled:
        @mark_raw
        def _cmd_locations_in_logic(self, filter_text: str = ""):
            """Print the list of locations currently accessible in logic"""
            currentState = self.ctx.updateTracker()
            for location in sorted(currentState.in_logic_locations):
                if filter_text in location:
                    logger.info(location)

    @mark_raw
    def _cmd_event_inventory(self, filter_text: str = ""):
        """Print the list of current event items in the inventory"""
        logger.info("Current Inventory:")
        currentState = self.ctx.updateTracker()
        for event in sorted(currentState.events):
            if filter_text in event:
                logger.info(event)

    @mark_raw
    def _cmd_event_locations(self, filter_text: str = ""):
        """Print the list of current event locations in logic"""
        logger.info("Current Event Locations:")
        currentState = self.ctx.updateTracker()
        for location in sorted(currentState.event_locations):
            if filter_text in location:
                logger.info(location)

    @mark_raw
    def _cmd_manually_collect(self, item_name: str = ""):
        """Manually adds an item name to the CollectionState to test"""
        self.ctx.tracker_core.manual_items.append(item_name)
        self.ctx.persist_seed_data()
        self.ctx.updateTracker()
        logger.info(f"Added {item_name} to manually collect.")

    def _cmd_reset_manually_collect(self):
        """Resets the list of items manually collected by /manually_collect"""
        self.ctx.tracker_core.manual_items = []
        self.ctx.persist_seed_data()
        self.ctx.updateTracker()
        logger.info("Reset manually collect.")

    @mark_raw
    def _cmd_ignore(self, location_name: str = ""):
        """Ignore a location so it doesn't appear in the tracker list"""
        currentWorld = self.ctx.tracker_core.get_current_world()
        if not currentWorld:
            logger.info("Game not yet loaded")
            return

        location_name_to_id = currentWorld.location_name_to_id
        if location_name not in location_name_to_id:
            logger.info(f"Unrecognized location {location_name}")
            return

        self.ctx.tracker_core.ignored_locations.add(location_name_to_id[location_name])
        self.ctx.persist_seed_data()
        self.ctx.updateTracker()
        logger.info(f"Added {location_name} to ignore list.")

    @mark_raw
    def _cmd_ignore_all(self):
        """Ignore all currently in logic locations... if that's something you want to do"""
        currentWorld = self.ctx.tracker_core.get_current_world()
        if not currentWorld:
            logger.error("Game not yet loaded")
            return
        updatetracker_ret = self.ctx.updateTracker()
        location_name_to_id = currentWorld.location_name_to_id
        for loc in updatetracker_ret.in_logic_locations:
            if loc in location_name_to_id:
                self.ctx.tracker_core.ignored_locations.add(location_name_to_id[loc])
        self.ctx.persist_seed_data()
        self.ctx.updateTracker()

    @mark_raw
    def _cmd_unignore(self, location_name: str = ""):
        """Stop ignoring a location so it appears in the tracker list again"""
        currentWorld = self.ctx.tracker_core.get_current_world()
        if not currentWorld:
            logger.info("Game not yet loaded")
            return

        location_name_to_id = currentWorld.location_name_to_id
        if location_name not in location_name_to_id:
            logger.info(f"Unrecognized location {location_name}")
            return

        location = location_name_to_id[location_name]
        if location not in self.ctx.tracker_core.ignored_locations:
            logger.info(f"{location_name} is not on ignore list.")
            return

        self.ctx.tracker_core.ignored_locations.remove(location)
        self.ctx.persist_seed_data()
        self.ctx.updateTracker()
        logger.info(f"Removed {location_name} from ignore list.")

    def _cmd_list_ignored(self):
        """List the ignored locations"""
        if len(self.ctx.tracker_core.ignored_locations) == 0:
            logger.info("No ignored locations")
            return
        if not self.ctx.game:
            logger.info("Game not yet loaded")
            return

        logger.info("Ignored locations:")
        location_names = [self.ctx.location_names.lookup_in_game(location) for location in self.ctx.tracker_core.ignored_locations]
        for location_name in sorted(location_names):
            logger.info(location_name)

    def _cmd_reset_ignored(self):
        """Reset the list of ignored locations"""
        self.ctx.tracker_core.ignored_locations.clear()
        self.ctx.persist_seed_data()
        self.ctx.updateTracker()
        logger.info("Reset ignored locations.")

    def _cmd_toggle_auto_tab(self):
        """Toggle the auto map tabbing function"""
        self.ctx.auto_tab = not self.ctx.auto_tab
        logger.info(f"Auto tracking currently {'Enabled' if self.ctx.auto_tab else 'Disabled'}")

    @mark_raw
    def _cmd_get_logical_path(self, dest_name: str = ""):
        """Finds a logical expected path to a particular location or region by name"""
        if not self.ctx.game:
            logger.info("Not yet loaded into a game")
            return
        if self.ctx.stored_data and "_read_race_mode" in self.ctx.stored_data and self.ctx.stored_data["_read_race_mode"]:
            logger.info("Logical Path is disabled during Race Mode")
            return
        if self.ctx.ui:
            self.ctx.ui.last_autofillable_command = "/get_logical_path"
        get_logical_path(self.ctx, dest_name)

    @mark_raw
    def _cmd_explain(self,lookup_name:str=""):
        """Explains the rule for a location, if the world supports it"""
        if not self.ctx.game:
            logger.info("Not yet loaded into a game")
            return
        if self.ctx.stored_data and "_read_race_mode" in self.ctx.stored_data and self.ctx.stored_data["_read_race_mode"]:
            logger.info("Explain is disabled during Race Mode")
            return
        if self.ctx.ui:
            self.ctx.ui.last_autofillable_command = "/explain"
        explain(self.ctx, lookup_name)

    @mark_raw
    def _cmd_explain_more(self, argument:str=""):
        """Asks the internal world to explain more, used to expand on /explain and /get_logical_path"""
        if not self.ctx.game:
            logger.info("Not yet loaded into a game")
            return
        if self.ctx.stored_data and "_read_race_mode" in self.ctx.stored_data and self.ctx.stored_data["_read_race_mode"]:
            logger.info("Explain is disabled during Race Mode")
            return
        explain_more(self.ctx, argument)

    def _cmd_faris_asked(self):
        """Print out the error message and any other information we think might be useful"""
        print("We're in commands")
        if self.ctx.tracker_core is not None:
            logger.error(self.ctx.tracker_core.gen_error)
            if self.ctx.tracker_core.launch_multiworld is not None:
                known_slots = [f"{slot_name} ({self.ctx.tracker_core.launch_multiworld.worlds[slot_id].game})" for slot_name, slot_id in self.ctx.tracker_core.launch_multiworld.world_name_lookup.items() if self.ctx.tracker_core.launch_multiworld.worlds[slot_id].game != "Archipelago"]
                logger.error(f"Known slots = [{', '.join(known_slots)}]")
            current_world = self.ctx.tracker_core.get_current_world()
            if current_world:
                version = getattr(current_world,"world_version",None)
                if version:
                    logger.error(f"Local World reports version = {version}")
        from worlds import failed_world_loads
        if failed_world_loads:
            logger.error(f"Worlds that failed to load [{', '.join(failed_world_loads)}]")
        if self.ctx.game:
            connected_cls = AutoWorld.AutoWorldRegister.world_types.get(self.ctx.game)
            if self.ctx.checksums[self.ctx.game] != connected_cls.get_data_package_data()["checksum"]:
                logger.error(f"Local checksum = {connected_cls.get_data_package_data()['checksum']} | remote checksum = {self.ctx.checksums[self.ctx.game]}")

def cmd_load_map(self: TrackerCommandProcessor, map_id: str = "0"):
    """Force a poptracker map id to be loaded"""
    if self.ctx.tracker_world is not None:
        self.ctx.load_map(map_id)
        self.ctx.updateTracker()
    else:
        logger.info("No world with internal map loaded")


def cmd_list_maps(self: TrackerCommandProcessor):
    """List the available maps to load with /load_map"""
    if self.ctx.tracker_world is not None:
        for i, map in enumerate(self.ctx.maps):
            logger.info("Map["+str(i)+"] = '"+map["name"]+"'")
    else:
        logger.info("No world with internal map loaded")

def cmd_reload_pack(self: TrackerCommandProcessor):
    """Force a reload of the map pack"""
    if self.ctx.game is not None:
        old_map_id = self.ctx.map_id
        self.ctx.disconnect_map()
        connected_cls = AutoWorld.AutoWorldRegister.world_types.get(self.ctx.game)
        if self.ctx.ui is not None and hasattr(connected_cls, "tracker_world"):
            self.ctx.tracker_world = UTMapTabData(self.ctx.slot, self.ctx.team, **getattr(connected_cls,"tracker_world",{}))
        elif self.ctx.ui is not None and hasattr(self.ctx.tracker_core.get_current_world(),"tracker_world"):
            self.ctx.tracker_world = UTMapTabData(self.ctx.slot, self.ctx.team, **getattr(self.ctx.tracker_core.get_current_world(),"tracker_world",{}))
        else:
            self.ctx.tracker_world = None
        if self.ctx.tracker_world is not None:
            self.ctx.load_pack(force_reload=True)
            self.ctx.enable_maps()
            self.ctx.load_map(old_map_id)
            self.ctx.updateTracker()
    else:
        logger.info("Somehow no game is loaded")

class TrackerGameContext(CommonContext):
    game = ""
    tags = CommonContext.tags | {"Tracker"}
    command_processor = TrackerCommandProcessor
    tracker_page = None
    map_page = None
    item_page = None
    tracker_world: UTMapTabData | None = None
    coord_dict: dict[int, list] = {}
    deferred_dict: dict[str, list] = {}
    ldeferred_dict: dict[str,list] = {}
    map_page_coords_func = lambda *args: {}
    item_page_funcs: list[Callable[[CommonContext, list], None]] = []
    watcher_task = None
    update_callback: Callable[[list[str]], bool] | None = None
    region_callback: Callable[[list[str]], bool] | None = None
    events_callback: Callable[[list[str]], bool] | None = None
    glitches_callback: Callable[[list[str]], bool] | None = None
    gen_error = None
    output_format = "Both"
    re_gen_passthrough = None
    local_items: list[NetworkItem] = []
    waiting_on_entrances = False
    logical_path_entrances: list[str] = []

    _auto_tab = True

    @property
    def auto_tab(self):
        return self._auto_tab

    @auto_tab.setter
    def auto_tab(self, value):
        self._auto_tab = value
        self.ui.auto_tab = value
        if value:
            self.load_map(None)
            self.updateTracker()

    @property
    def tracker_items_received(self):
        if not (self.items_handling & 0b010):
            return self.items_received + self.local_items
        else:
            return self.items_received

    def update_tracker_items(self):
        self.local_items = [self.locations_info[location] for location in self.checked_locations
                            if location in self.locations_info and
                            self.locations_info[location].player == self.slot]

    def scout_checked_locations(self):
        unknown_locations = [location for location in self.checked_locations
                             if location not in self.locations_info]
        if unknown_locations:
            asyncio.create_task(self.send_msgs([{"cmd": "LocationScouts",
                                                 "locations": unknown_locations,
                                                 "create_as_hint": 0}]))

    def __init__(self, server_address, password, no_connection: bool = False, print_list: bool = False, print_count: bool = False):
        if no_connection:
            from worlds import network_data_package
            self.item_names = self.NameLookupDict(self, "item")
            self.location_names = self.NameLookupDict(self, "location")
            self.update_data_package(network_data_package)
        else:
            super().__init__(server_address, password)
        self.items_handling = ITEMS_HANDLING
        self.quit_after_update = print_list or print_count
        self.print_list = print_list
        self.print_count = print_count
        self.location_icons = []
        self.root_pack_path = None
        self.map_id = None
        self.defered_entrance_datastorage_keys = []
        self.defered_entrance_callback = None
        self.tracker_core = TrackerCore(logger,print_list,print_count)
        self.tracker_core.set_set_page(self.set_page)
        self.tracker_core.set_log_to_tab(self.log_to_tab)
        self.tracker_core.set_clear_page(self.clear_page)
        self.tracker_core.set_get_ut_color(get_ut_color)

    def print_json(self, packets: list[JSONMessagePart]):
        self.on_print_json({"data":packets}) # I hate this

    def updateTracker(self) -> CurrentTrackerState:
        if self.disconnected_intentionally: return CurrentTrackerState.init_empty_state()
        self.tracker_core.set_missing_locations(self.missing_locations)
        self.tracker_core.set_items_received(self.tracker_items_received)
        hints = {}
        if f"_read_hints_{self.team}_{self.slot}" in self.stored_data:
            from NetUtils import HintStatus
            hints = { hint["location"]:hint["status"] for hint in self.stored_data[f"_read_hints_{self.team}_{self.slot}"] if hint["status"] not in [HintStatus.HINT_FOUND, HintStatus.HINT_AVOID ]and self.slot_concerns_self(hint["finding_player"]) }
        self.tracker_core.set_hints( hints)
        try:
            updateTracker_ret = self.tracker_core.updateTracker()
        except Exception as e:
            self.disconnected_intentionally = True
            async_start(self.disconnect(False), name="disconnecting")
            raise e
        if updateTracker_ret.state is None:
            if self.tracker_page is not None: self.tracker_page.addLine("Something went wrong, run /faris_asked and post the result in the Universal Tracker discord channel", False)
            return updateTracker_ret # core.updateTracker failed, just pass it along
        current_world = self.tracker_core.get_current_world()
        if current_world is None:
            return updateTracker_ret #something has gone VERY badly, should never happen but makes the type checker happy
        if self.tracker_page:
            self.tracker_page.refresh_from_data()
        if self.update_callback is not None:
            self.update_callback(updateTracker_ret.in_logic_locations)
        if self.region_callback is not None:
            self.region_callback(updateTracker_ret.in_logic_regions)
        if self.events_callback is not None:
            self.events_callback(updateTracker_ret.events)
        if self.glitches_callback is not None:
            self.glitches_callback(updateTracker_ret.glitched_locations)
        if len(self.tracker_core.ignored_locations) > 0:
            self.log_to_tab(f"{len(self.tracker_core.ignored_locations)} ignored locations")
        if len(updateTracker_ret.in_logic_locations) == 0:
            self.log_to_tab("All " + str(len(self.checked_locations)) + " accessible locations have been checked! Congrats!")
        if self.tracker_world is not None and self.ui is not None:
            # ctx.load_map()
            for location in self.server_locations:
                relevent_coords = self.coord_dict.get(location, [])
                if not relevent_coords:
                    continue

                if location in self.checked_locations or location in self.tracker_core.ignored_locations:
                    status = "collected"
                elif location in self.tracker_core.locations_available:
                    status = "in_logic"
                elif location in self.tracker_core.glitched_locations:
                    status = "glitched"
                else:
                    status = "out_of_logic"
                if location in hints:
                    status = "hinted_"+status
                for coord in relevent_coords:
                    coord.update_status(location, status)
            entrance_cache = list(self.tracker_core.multiworld.regions.entrance_cache[self.tracker_core.player_id].keys())
            for entrance_name in entrance_cache:
                relevent_coords = self.deferred_dict.get(entrance_name,[])
                if not relevent_coords:
                    continue
                temp_entrance = current_world.get_entrance(entrance_name)
                if temp_entrance.name in self.logical_path_entrances:
                    status = "path"
                elif temp_entrance.can_reach(updateTracker_ret.state):
                    if temp_entrance.connected_region:
                        status = "passed"
                    else:
                        status = "passable"
                elif updateTracker_ret.glitches_state and temp_entrance.can_reach(updateTracker_ret.glitches_state):
                    if temp_entrance.connected_region:
                        status = "glitched_passed"
                    else:
                        status = "glitched_passable"
                else:
                    status = "impassable"
                for coord in relevent_coords:
                    coord.update_status(entrance_name, status)
            event_loc_cache = [loc for loc in current_world.get_locations() if loc.address is None and loc.parent_region is not None]
            for loc in event_loc_cache:
                relevent_coords = self.ldeferred_dict.get(loc.name,[])
                if not relevent_coords:
                    continue
                if not loc.parent_region:
                    continue #Should never be here?
                if loc.parent_region.can_reach(updateTracker_ret.state):
                    if loc.can_reach(updateTracker_ret.state):
                        status = "passed"
                    else:
                        status = "passable"
                elif updateTracker_ret.glitches_state and loc.parent_region.can_reach(updateTracker_ret.glitches_state):
                    if loc.can_reach(updateTracker_ret.glitches_state):
                        status = "glitched_passed"
                    else:
                        status = "glitched_passable"
                else:
                    status = "impassable"
                for coord in relevent_coords:
                    coord.update_status(loc.name, status)
        if self.map_page:
            self.map_page.update_items(updateTracker_ret.all_items.items(), self.tracker_core.manual_items)
        if self.item_page:
            self.item_page.update_items(updateTracker_ret.all_items.items(), self.tracker_core.manual_items)
        if self.quit_after_update and not self.waiting_on_entrances:
            name = self.player_names[self.slot]
            if self.print_count:
                logger.error(f"Game: {self.game} | Slot Name : {name} | In logic locations : {len(updateTracker_ret.in_logic_locations)}")
            if self.print_list:
                for i in updateTracker_ret.readable_locations:
                    logger.error(i)
            self.exit_event.set()

        if hasattr(self, "tracker_total_locs_label"):
            self.tracker_total_locs_label.text = f"Locations: {len(self.checked_locations)}/{self.total_locations}"
        if hasattr(self, "tracker_logic_locs_label"):
            self.tracker_logic_locs_label.text = f"In Logic: {len(updateTracker_ret.in_logic_locations)}"
        if hasattr(self, "tracker_glitched_locs_label"):
            self.tracker_glitched_locs_label.text = f"Glitched: [color={get_ut_color('glitched')}]{len(updateTracker_ret.glitched_locations)}[/color]"
        if hasattr(self, "tracker_hinted_locs_label"):
            self.tracker_hinted_locs_label.text = f"Hinted: [color={get_ut_color('hinted_in_logic')}]{len(updateTracker_ret.hinted_locations)}[/color]"
        if hasattr(self, "tracker_go_mode_label"):
            if self.tracker_core.multiworld.has_beaten_game(updateTracker_ret.state,current_world.player):
                self.tracker_go_mode_label.text = f"Go mode: [color={get_ut_color('in_logic')}]Yes[/color]"
            elif updateTracker_ret.glitches_state and self.tracker_core.multiworld.has_beaten_game(updateTracker_ret.glitches_state,current_world.player):
                self.tracker_go_mode_label.text = f"Go mode: [color={get_ut_color('glitched')}]Glitched[/color]"
            else:
                self.tracker_go_mode_label.text = f"Go mode: [color={get_ut_color('out_of_logic')}]No[/color]"

        return updateTracker_ret

    def parse_layout_node(self, node, curr_path, is_tab=False):
        if is_tab:
            name = node["title"]
            curr_path = name if curr_path is None else f"{curr_path}/{name}"
        else:
            name = None
        maps = []

        if "type" in node and node["type"] == "map":
            maps = node["maps"]
            if curr_path is not None:
                if len(maps) == 1:
                    self.map_to_name[maps[0]] = curr_path
                else:
                    for m in maps:
                        self.map_to_name[m] = f"{curr_path}/{m}"
        elif "content" in node:
            if isinstance(node["content"], list):
                for item in node["content"]:
                    result = self.parse_layout_node(item, curr_path)
                    if isinstance(result, list):
                        maps.extend(result)
                    elif result:
                        maps.append(result)
            else:
                result = self.parse_layout_node(node["content"], curr_path)
                if result:
                    maps = result
        elif "tabs" in node:
            if isinstance(node["tabs"], list):
                for item in node["tabs"]:
                    result = self.parse_layout_node(item, curr_path, True)
                    if isinstance(result, list):
                        maps.extend(result)
                    elif result:
                        maps.append(result)
            else:
                result = self.parse_layout_node(node["tabs"], curr_path, True)
                if result:
                    maps = result

        return (name, maps) if name is not None else maps

    def parse_map_group_node_names(self, node: str | tuple, curr_path: str, has_siblings: bool):
        if isinstance(node, str):
            if has_siblings:
                curr_path = node if curr_path is None else f"{curr_path}/{node}"
            self.map_to_name[node] = curr_path
        else:
            name = node[0]
            curr_path = name if curr_path is None else f"{curr_path}/{name}"
            if isinstance(node[1], list):
                for x in node[1]:
                    self.parse_map_group_node_names(x, curr_path, len(node[1]) > 1)
            else:
                self.parse_map_group_node_names(node[1], curr_path, False)

    def parse_map_groups(self):
        self.map_to_name = {}
        if self.tracker_world.map_page_groups is not None:
            self.map_groups = self.tracker_world.map_page_groups
            for x in self.map_groups:
                self.parse_map_group_node_names(x, None, True)
            return
        all_layouts = []
        for layout in self.layouts:
            maps = []
            for key, node in layout.items():
                result = self.parse_layout_node(node, None)
                if result:
                    maps.extend(result)
            if maps:
                all_layouts.extend(maps)
        self.map_groups = all_layouts

    def load_pack(self, force_reload=False):
        assert self.tracker_core.player_id is not None
        assert self.tracker_world is not None
        current_world = self.tracker_core.get_current_world()
        assert current_world
        self.maps = []
        self.locs = []
        self.layouts = []
        items = []
        if self.tracker_world.external_pack_key:
            assert current_world.settings
            try:
                from zipfile import is_zipfile
                packRef = current_world.settings[self.tracker_world.external_pack_key]
                if packRef == "" or (packRef is None and force_reload):
                    prompt_desc = getattr(current_world.settings[self.tracker_world.external_pack_key],"ut_dialog_name","Select Poptracker pack")
                    packRef = open_filename(prompt_desc, filetypes=[("Poptracker Pack", [".zip"])])
                    current_world.settings[self.tracker_world.external_pack_key] = packRef
                    current_world.settings._changed = True
                if packRef:
                    if is_zipfile(packRef):
                        prefix = ""
                        if self.tracker_world.nested_pack:
                            prefix = f"{os.path.splitext(os.path.basename(packRef))[0]}/" # get basename without extension from <https://stackoverflow.com/a/678242>
                        current_world.settings.update({self.tracker_world.external_pack_key: packRef})
                        current_world.settings._changed = True
                        if self.tracker_world.map_page_folder:
                            PACK_NAME = current_world.__class__.__module__
                            for map_page in self.tracker_world.map_page_maps:
                                self.maps += load_json(PACK_NAME, f"/{self.tracker_world.map_page_folder}/{map_page}")
                            for loc_page in self.tracker_world.map_page_locations:
                                self.locs += load_json(PACK_NAME, f"/{self.tracker_world.map_page_folder}/{loc_page}")
                            for layout_page in self.tracker_world.map_page_layouts:
                                self.layouts.append(load_json(PACK_NAME, f"/{self.tracker_world.map_page_folder}/{layout_page}"))
                            for item_page in self.tracker_world.item_page_items:
                                if item_page:
                                    items += load_json(PACK_NAME, f"/{self.tracker_world.map_page_folder}/{item_page}")
                        else:
                            for map_page in self.tracker_world.map_page_maps:
                                self.maps += load_json_zip(packRef, f"{prefix}{map_page}")
                            for loc_page in self.tracker_world.map_page_locations:
                                self.locs += load_json_zip(packRef, f"{prefix}{loc_page}")
                            for layout_page in self.tracker_world.map_page_layouts:
                                self.layouts.append(load_json_zip(packRef, f"{prefix}{layout_page}"))
                            for item_page in self.tracker_world.item_page_items:
                                if item_page:
                                    items += load_json_zip(packRef, f"{prefix}{item_page}")
                    else:
                        current_world.settings.update({self.tracker_world.external_pack_key: ""}) #failed to find a pack, prompt next launch
                        current_world.settings._changed = True
                        self.tracker_world = None
                        return
                else:
                    current_world.settings[self.tracker_world.external_pack_key] = None
                    self.tracker_world = None
                    return
            except Exception as e:
                logger.error("Selected poptracker pack was invalid")
                tb = traceback.format_exc()
                logger.error(tb)
                current_world.settings[self.tracker_world.external_pack_key] = ""
                current_world.settings._changed = True
                self.tracker_world = None
                return
        else:
            PACK_NAME = current_world.__class__.__module__
            for map_page in self.tracker_world.map_page_maps:
                self.maps += load_json(PACK_NAME, f"/{self.tracker_world.map_page_folder}/{map_page}")
            for loc_page in self.tracker_world.map_page_locations:
                self.locs += load_json(PACK_NAME, f"/{self.tracker_world.map_page_folder}/{loc_page}")
            for layout_page in self.tracker_world.map_page_layouts:
                self.layouts.append(load_json(PACK_NAME, f"/{self.tracker_world.map_page_folder}/{layout_page}"))
            for item_page in self.tracker_world.item_page_items:
                if item_page:
                    items += load_json(PACK_NAME, f"/{self.tracker_world.map_page_folder}/{item_page}")
        self.parse_map_groups()
        self.load_map(None)
        for func in self.item_page_funcs:
            func(self, { item["name"]: item for item in items })

    def set_root_pack_path(self):
        if self.tracker_world.external_pack_key:
            from zipfile import is_zipfile
            packRef = self.tracker_core.get_current_world().settings[self.tracker_world.external_pack_key]
            if packRef and is_zipfile(packRef):
                self.root_pack_path = f"ap:zip:{packRef}"
                if self.tracker_world.nested_pack:
                    prefix = f"{os.path.splitext(os.path.basename(packRef))[0]}" # get basename without extension from <https://stackoverflow.com/a/678242>
                    self.root_pack_path += f"/{prefix}"
            else:
                logger.error("Player poptracker doesn't seem to exist :< (must be a zip file)")
                return
        else:
            PACK_NAME = self.tracker_core.get_current_world().__class__.__module__
            self.root_pack_path = f"ap:{PACK_NAME}/{self.tracker_world.map_page_folder}"

    def load_map(self, map_id: Union[int, str, None]):
        """REMEMBER TO RUN UPDATE_TRACKER!"""
        if not self.ui or self.tracker_world is None:
            return
        if map_id is None:
            key = self.tracker_world.map_page_setting_key or f"{self.slot}_{self.team}_{UT_MAP_TAB_KEY}"
            map_id = self.tracker_world.map_page_index(self.stored_data.get(key, ""))
            if not self.auto_tab or map_id < 0 or map_id >= len(self.maps):
                if self.tracker_world.item_page_items and self.tracker_world.item_page_item_layouts:
                    self.set_root_pack_path() # ugh, even when there are no maps, we need the root pack path for the item tracker. This feels messy though (...but it works)
                return  # special case, don't load a new map
        if self.map_id is not None and self.map_id == map_id:
            return  # map already loaded
        m = None
        if isinstance(map_id, str) and not map_id.isdecimal():
            for map in self.maps:
                if map["name"] == map_id:
                    m = map
                    map_id = self.maps.index(map)
                    break
            else:
                logger.error("Attempted to load a map that doesn't exist")
                return
        else:
            if isinstance(map_id, str):
                map_id = int(map_id)
            if map_id is None or map_id < 0 or map_id >= len(self.maps):
                logger.error("Attempted to load a map that doesn't exist")
                return
            m = self.maps[map_id]
        self.map_id = map_id
        if self.map_to_name is not None:
            self.ui.current_map = self.map_to_name.get(m["name"], m["name"])
        else:
            self.ui.current_map = m["name"]
        location_name_to_id = AutoWorld.AutoWorldRegister.world_types[self.game].location_name_to_id
        # m = [m for m in self.maps if m["name"] == map_name]
        
        self.set_root_pack_path()

        self.ui.source = f"{self.root_pack_path}/{m['img']}"
        self.ui.loc_size = m["location_size"] if "location_size" in m else 65  # default location size per poptracker/src/core/map.h
        self.ui.loc_icon_size = m["location_icon_size"] if "location_icon_size" in m else self.ui.loc_size
        self.ui.loc_border = m["location_border_thickness"] if "location_border_thickness" in m else 8  # default location size per poptracker/src/core/map.h
        temp_locs = [location for location in self.locs]
        map_locs = []
        current_world = self.tracker_core.get_current_world()
        assert current_world
        hidden_locations = getattr(current_world, "ut_map_page_hidden_locations", {})
        current_hidden_locs:list[int] = hidden_locations.get(m["name"], [])
        if self.tracker_core.hide_excluded:
            current_hidden_locs.extend([loc.address for loc in current_world.get_locations() if loc.address is not None and loc.progress_type == LocationProgressType.EXCLUDED])
        while temp_locs:
            temp_loc = temp_locs.pop()
            if "map_locations" in temp_loc:
                if "name" not in temp_loc:
                    temp_loc["name"] = ""
                map_locs.append(temp_loc)
            elif "children" in temp_loc:
                temp_locs.extend(temp_loc["children"])
        coords = {
            (map_loc["x"], map_loc["y"]):
                ([location_name_to_id[section["name"]] for section in location["sections"]
                  if "name" in section and section["name"] in location_name_to_id
                  and location_name_to_id[section["name"]] in self.server_locations
                  and not location_name_to_id[section["name"]] in current_hidden_locs],
                 map_loc.get("size"))
            for location in map_locs
            for map_loc in location["map_locations"]
            if map_loc["map"] == m["name"] and any(
                "name" in section and section["name"] in location_name_to_id
                and location_name_to_id[section["name"]] in self.server_locations
                and location_name_to_id[section["name"]] not in current_hidden_locs
                for section in location["sections"]
            )
        }
        poptracker_name_mapping = self.tracker_world.poptracker_name_mapping
        if poptracker_name_mapping:
            tempCoords = {  # compat coords
                (map_loc["x"], map_loc["y"]):
                    ([poptracker_name_mapping[f'{location["name"]}/{section["name"]}'] for section in location["sections"]
                      if "name" in section and f'{location["name"]}/{section["name"]}' in poptracker_name_mapping
                      and poptracker_name_mapping[f'{location["name"]}/{section["name"]}'] in self.server_locations
                      and poptracker_name_mapping[f'{location["name"]}/{section["name"]}'] not in current_hidden_locs],
                     map_loc.get("size"))
                for location in map_locs
                for map_loc in location["map_locations"]
                if map_loc["map"] == m["name"]
                   and any("name" in section and f'{location["name"]}/{section["name"]}' in poptracker_name_mapping
                           and poptracker_name_mapping[f'{location["name"]}/{section["name"]}'] in self.server_locations
                           and poptracker_name_mapping[f'{location["name"]}/{section["name"]}'] not in current_hidden_locs
                           for section in location["sections"])
            }
            for maploc, (seclist, size) in tempCoords.items():
                if maploc in coords:
                    coords[maploc] = (coords[maploc][0] + seclist, coords[maploc][1] or size)
                else:
                    coords[maploc] = (seclist, size)
        entrance_cache = list(self.tracker_core.multiworld.regions.entrance_cache[self.tracker_core.player_id].keys())
        hidden_entrances = getattr(self.tracker_core.get_current_world(), "ut_map_page_hidden_entrances", {})
        current_hidden_entrances = hidden_entrances.get(m["name"], [])
        dcoords = {
            (map_loc["x"], map_loc["y"]): ([section["name"] for section in location["sections"]
                                            if "name" in section and section["name"] in entrance_cache
                                            and section["name"] not in current_hidden_entrances],
                                           map_loc.get("size"))
            for location in map_locs
            for map_loc in location["map_locations"]
            if map_loc["map"] == m["name"] and any(
                "name" in section and section["name"] in entrance_cache
                and section["name"] not in current_hidden_entrances for section in location["sections"]
            )
        }
        poptracker_entrance_mapping = self.tracker_world.poptracker_entrance_mapping
        if poptracker_entrance_mapping:
            tempCoords = {
                (map_loc["x"], map_loc["y"]): ([poptracker_entrance_mapping[section["name"]] for section in location["sections"]
                                                if "name" in section and section["name"] in poptracker_entrance_mapping
                                                and poptracker_entrance_mapping[section["name"]] in entrance_cache
                                                and poptracker_entrance_mapping[section["name"]] not in current_hidden_entrances],
                                               map_loc.get("size"))
                for location in map_locs
                for map_loc in location["map_locations"]
                if map_loc["map"] == m["name"] and any(
                    "name" in section and section["name"] in poptracker_entrance_mapping
                    and poptracker_entrance_mapping[section["name"]] in entrance_cache
                    and poptracker_entrance_mapping[section["name"]] not in current_hidden_entrances
                    for section in location["sections"]
                )
            }
            for maploc, (seclist, size) in tempCoords.items():
                if maploc in dcoords:
                    dcoords[maploc] = (dcoords[maploc][0] + seclist, dcoords[maploc][1] or size)
                else:
                    dcoords[maploc] = (seclist, size)
        event_loc_cache = [loc.name for loc in self.tracker_core.get_current_world().get_locations() if loc.address is None and loc.parent_region is not None]
        hidden_events = getattr(self.tracker_core.get_current_world(), "ut_map_page_hidden_events", {})
        current_hidden_events = hidden_events.get(m["name"], [])
        dlcoords = {
            (map_loc["x"], map_loc["y"]): ([section["name"] for section in location["sections"] if
                                            "name" in section and section["name"] in event_loc_cache and section["name"] not in current_hidden_events],
                                           map_loc.get("size"))
            for location in map_locs
            for map_loc in location["map_locations"]
            if map_loc["map"] == m["name"] and any(
                "name" in section and section["name"] in event_loc_cache
                and section["name"] not in current_hidden_events
                for section in location["sections"]
            )
        }
        both_dcoords = set(entrance_cache).intersection(set(event_loc_cache))
        if both_dcoords:
            for _, (temp_names, _) in dcoords.items():
                if both_dcoords.intersection(temp_names):
                    logger.error("Mixing of entrance and event names, map will refuse to load")
                    return
            for _, (temp_names, _) in dlcoords.items():
                if both_dcoords.intersection(temp_names):
                    logger.error("Mixing of entrance and event names, map will refuse to load")
                    return
        self.coord_dict, self.deferred_dict, self.ldeferred_dict = self.map_page_coords_func(coords, dcoords, dlcoords,
                                                                                             self.tracker_core.use_split, self.ui.loc_size)
        if self.tracker_world.location_setting_key:
            self.update_location_icon_coords()
        if self.map_page:
            self.map_page.recenter_view()

    def clear_page(self):
        if self.tracker_page is not None:
            self.tracker_page.resetData()

    def set_page(self, line: str):
        if self.tracker_page is not None:
            self.tracker_page.data = [{"text": line}]

    def log_to_tab(self, line: str, sort: bool = False):
        if self.tracker_page is not None:
            self.tracker_page.addLine(line, sort)

    def set_callback(self, func: Callable[[list[str]], bool] | None = None):
        self.update_callback = func

    def set_region_callback(self, func: Callable[[list[str]], bool] | None = None):
        self.region_callback = func

    def set_events_callback(self, func: Callable[[list[str]], bool] | None = None):
        self.events_callback = func

    def set_glitches_callback(self, func: Callable[[list[str]], bool] | None = None):
        self.glitches_callback = func

    def build_gui(self, manager: "GameManager"):
        from kivy.uix.boxlayout import BoxLayout
        from kivy.uix.relativelayout import RelativeLayout
        from kivy.uix.stacklayout import StackLayout
        from kivy.uix.label import Label
        from kivy.uix.effectwidget import EffectWidget, MonochromeEffect
        from kvui import MDRecycleView, HoverBehavior, MDLabel, MDDivider
        from kivy.uix.behaviors import ButtonBehavior
        from kivymd.uix.tooltip import MDTooltip
        from kivy.uix.widget import Widget
        from kivy.uix.scatterlayout import ScatterLayout
        from kivy.uix.stencilview import StencilView
        from kivy.graphics.transformation import Matrix
        from kivy.properties import StringProperty, NumericProperty, BooleanProperty
        from kivy.metrics import dp
        from kvui import ApAsyncImage, ToolTip
        from .TrackerKivy import SomethingNeatJustToMakePythonHappy

        class BoxStencil(BoxLayout, StencilView):
            pass

        # ScatterLayout allows for panning with mouse but not scrolling to zoom (only multi-finger pinch)
        # so we add our own mouse scroll handler
        class ScrollWheelZoomScatterLayout(ScatterLayout):
            zoomOutFactor = 1.1
            zoomInFactor = 1 / zoomOutFactor
            def on_touch_down(self, touch):
                if self.parent and not self.parent.collide_point(*touch.pos):
                    return False
                # Kind of confusing but mouse scroll is under touch
                if touch.is_mouse_scrolling:
                    factor = self.zoomInFactor if touch.button == 'scrollup' else self.zoomOutFactor
                    # Check if new zoom is within limits so user is less likely to lose the map
                    if self.scale_min <= self.scale * factor <= self.scale_max:
                        mat = Matrix().scale(factor, factor, 1)
                        self.apply_transform(mat, anchor=touch.pos)
                    return True
                return super().on_touch_down(touch)

            # We have to overwrite all the touch actions to return False since otherwise it blocks
            # clicks to other UI elements, even when it's clipped by the stencil view. Not sure
            # if Kivy has a better way to keep the scatterlayout from escaping its view.
            def on_touch_move(self, touch):
                if touch in self._touches:
                    return super().on_touch_move(touch)
                return False

            def on_touch_up(self, touch):
                if touch in self._touches:
                    return super().on_touch_up(touch)
                return False

            def recenter_view(self):
                self.scale = 1.0
                self.pos = (0, 0)
                self.transform = Matrix()

        class CheckItem(BoxLayout):
            text = StringProperty()
            active = BooleanProperty()

        class TrackerLayout(BoxLayout):
            pass

        class TrackerTooltip(ToolTip):
            pass

        class TrackerView(MDRecycleView):
            from kivymd.effects.stiffscroll import StiffScrollEffect
            effect_cls = StiffScrollEffect

            def __init__(self, **kwargs):
                super().__init__(**kwargs)
                self.data = []
                self.data.append({"text": f"Tracker {UT_VERSION} Initializing for AP version {__version__}"})

            def resetData(self):
                self.data.clear()

            def addLine(self, line: str, sort: bool = False):
                self.data.append({"text": line})
                if sort:
                    logging.warning("Sorting in TrackerClient is deprecated.")

        class ApLocationIcon(ApAsyncImage):
            pass

        class ApLocation(HoverBehavior, Widget, MDTooltip):
            from kivy.properties import DictProperty, ColorProperty
            locationDict = DictProperty()

            def __init__(self, sections, parent, **kwargs):
                for location_id in sections:
                    self.locationDict[location_id] = "none"
                    self.tracker_page = parent
                self.bind(locationDict=self.update_color)
                super().__init__(**kwargs)
                self._tooltip = TrackerTooltip(text="Test")
                self._tooltip.markup = True

            def on_enter(self):
                from kivy.clock import Clock
                self._tooltip.text = self.get_text()
                if getattr(self._tooltip,"parent",None):
                    self.remove_tooltip()
                Clock.schedule_once(self.display_tooltip,0)

            def on_leave(self):
                self.animation_tooltip_dismiss()

            def transform_to_pop_coords(self,x,y):
                x2 = (x)
                y2 = (self.tracker_page.height - y)
                x3 = x2 - (self.tracker_page.x + (self.tracker_page.width - self.tracker_page.norm_image_size[0])/2)
                y3 = y2 + (self.tracker_page.y - (self.tracker_page.height - self.tracker_page.norm_image_size[1])/2)
                x4 = x3 / ((self.tracker_page.norm_image_size[0] / self.tracker_page.texture_size[0]) if self.tracker_page.texture_size[0] > 0 else 1)
                y4 = y3 / ((self.tracker_page.norm_image_size[1] / self.tracker_page.texture_size[1]) if self.tracker_page.texture_size[0] > 0 else 1)
                x5 = x4 + self.width/2
                y5 = y4 + self.width/2
                return (x5,y5)

            def on_mouse_pos(self, window, pos): #this does nothing, but it's kept here to make adding debug prints easier
                return super().on_mouse_pos(window, pos)

            def to_window(self, x, y):
                if getattr(self,"border_point",None):
                    return self.border_point
                elif getattr(self,"enter_point",None):
                    return self.enter_point
                else:
                    return self.tracker_page.to_window(x,y)

            def to_widget(self, x, y):
                return self.transform_to_pop_coords(*self.tracker_page.to_widget(x,y))

            def update_status(self, location, status):
                if location in self.locationDict:
                    if self.locationDict[location] != status:
                        self.locationDict[location] = status

            def get_text(self):
                ctx = manager.get_running_app().ctx
                location_id_to_name = AutoWorld.AutoWorldRegister.world_types[ctx.game].location_id_to_name
                sReturn = []
                for loc,status in self.locationDict.items():
                    color = get_ut_color("collected_light")
                    if status in ["in_logic","out_of_logic","glitched","hinted_in_logic","hinted_out_of_logic","hinted_glitched"]:
                        color = get_ut_color(status)
                    sReturn.append(f"{location_id_to_name[loc]} : [color={color}]{status}[/color]")
                return "\n".join(sReturn)

            def update_color(self, locationDict):
                return

        class ApLocationDeferred(ApLocation):
            from kivy.properties import ColorProperty
            color = ColorProperty("#"+get_ut_color("error"))
            def __init__(self, sections, parent, entrance, **kwargs):
                super().__init__(sections, parent, **kwargs)
                self.entrance = entrance

            @staticmethod
            def update_color(self, entranceDict):
                path = any(status == "path" for status in entranceDict.values())
                passable = any(status == "passable" for status in entranceDict.values())
                impassable = any(status == "impassable" for status in entranceDict.values())
                g_passable = any(status == "glitched_passable" for status in entranceDict.values())
                g_impassable = any(status == "glitched_passed" for status in entranceDict.values())
                if path:
                    self.color = "#"+get_ut_color("hinted") #This shouldn't happen for locations, but entrances will have them
                elif passable:
                    self.color = "#"+get_ut_color("in_logic")
                elif g_passable:
                    self.color = "#"+get_ut_color("hinted_glitched")
                elif g_impassable:
                    self.color = "#"+get_ut_color("glitched")
                elif impassable:
                    self.color = "#"+get_ut_color("out_of_logic")
                else:
                    self.color = "#"+get_ut_color("collected")

            def get_text(self):
                ctx = manager.get_running_app().ctx
                host_world:AutoWorld.World = ctx.tracker_core.get_current_world()
                sReturn = []
                for entrance, status in self.locationDict.items():
                    color = get_ut_color("out_of_logic")
                    if status == "path":
                        color = get_ut_color("hinted")
                    elif status == "passed":
                        color = get_ut_color("collected_light")
                    elif status == "passable":
                        color = get_ut_color("in_logic")
                    elif status == "glitched_passable":
                        color = get_ut_color("hinted_glitched")
                    elif status == "glitched_passed":
                        color = get_ut_color("glitched")
                    poptracker_entrance_mapping: dict[str, str] | None = ctx.tracker_world.poptracker_entrance_mapping
                    if poptracker_entrance_mapping:
                        try:
                            entrance_name = next(key for key in poptracker_entrance_mapping if poptracker_entrance_mapping[key] == entrance)
                        except StopIteration:
                            entrance_name = entrance
                    else:
                        entrance_name = entrance
                    sReturn.append(f"{entrance_name} : [color={color}]{status}[/color]")
                    if host_world:
                        if self.entrance:
                            real_entrance = host_world.get_entrance(entrance)
                            if real_entrance.connected_region:
                                sReturn.append(f" - connects to ({real_entrance.connected_region.name})")
                return "\n".join(sReturn)


        class APLocationMixed(ApLocation):
            from kivy.properties import ColorProperty
            color = ColorProperty("#"+get_ut_color("error"))

            def __init__(self, sections, parent, **kwargs):
                super().__init__(sections, parent, **kwargs)

            @staticmethod
            def update_color(self, locationDict):
                glitches = any(status.endswith("glitched") for status in locationDict.values())
                in_logic = any(status.endswith("in_logic") for status in locationDict.values())
                out_of_logic = any(status.endswith("out_of_logic") for status in locationDict.values())
                hinted = any(status.startswith("hinted") for status in locationDict.values())

                if in_logic and (out_of_logic or (glitches and hinted)):
                    self.color = "#"+get_ut_color("mixed_logic")
                elif glitches and hinted:
                    self.color = "#"+get_ut_color("hinted_glitched")
                elif hinted and out_of_logic:
                    self.color = "#"+get_ut_color("hinted_out_of_logic")
                elif hinted:
                    self.color = "#"+get_ut_color("hinted")
                elif glitches and in_logic:
                    self.color = "#"+get_ut_color("in_logic_glitched")
                elif glitches and out_of_logic:
                    self.color = "#"+get_ut_color("out_of_logic_glitched")
                elif in_logic:
                    self.color = "#"+get_ut_color("in_logic")
                elif out_of_logic:
                    self.color = "#"+get_ut_color("out_of_logic")
                elif glitches:
                    self.color = "#"+get_ut_color("glitched")
                else:
                    self.color = "#"+get_ut_color("collected")

        class APLocationSplit(ApLocation):
            from kivy.properties import ColorProperty
            color_1 = ColorProperty("#"+get_ut_color("error"))
            color_2 = ColorProperty("#"+get_ut_color("error"))
            color_3 = ColorProperty("#"+get_ut_color("error"))
            color_4 = ColorProperty("#"+get_ut_color("error"))
            def __init__(self, sections, parent, **kwargs):
                super().__init__(sections, parent, **kwargs)

            @staticmethod
            def update_color(self, locationDict):
                #glitches = any(status.endswith("glitched") for status in locationDict.values())

                color_list = Counter()
                def sort_status(pair) -> float:
                    if pair[0] == "out_of_logic": return 0
                    if pair[0] == "in_logic": return 999999999
                    if pair[0] == "hinted_in_logic": return 8888888
                    return pair[1] + (ord(pair[0][0])/10)

                for status in locationDict.values():
                    if status == "collected": #ignore collected
                        continue
                    color_list[status] += 1

                color_list = [k for k,v in sorted(color_list.items(),key=sort_status,reverse=True)]
                if color_list:
                    color_list = (color_list * max(2, (4 // len(color_list))))[:4]
                    self.color_1="#"+get_ut_color(color_list[0])
                    self.color_2="#"+get_ut_color(color_list[1])
                    self.color_3="#"+get_ut_color(color_list[2])
                    self.color_4="#"+get_ut_color(color_list[3])
                else:
                    self.color_1="#"+get_ut_color("collected")
                    self.color_2="#"+get_ut_color("collected")
                    self.color_3="#"+get_ut_color("collected")
                    self.color_4="#"+get_ut_color("collected")

        class ApItemGridHeader(Label):
            pass

        class ApItemGrid(StackLayout):
            pass

        class ApItemIcon(HoverBehavior, ButtonBehavior, MDTooltip):
            from kivy.properties import ColorProperty
            item_id: int
            item_name: str
            grid: ApItemGrid
            modified: bool
            marker_alpha = NumericProperty(0)
            marker_color = ColorProperty("#"+get_ut_color("mixed_logic"))

            manual_collect_callback: Callable[[str], None] = lambda *_: {}
            manual_uncollect_callback: Callable[[str], None] = lambda *_: {}
            manual_reset_callback: Callable[[str], None] = lambda *_: {}

            def __init__(self, grid, id, name, **kwargs):
                super().__init__(**kwargs)
                self.grid = grid
                self.item_id = id
                self.item_name = name
                self._tooltip = TrackerTooltip(text=name)
                self._tooltip_display_delay = 0
                self.modified = False

            def set_modified(self, modified: bool):
                if self.modified != modified:
                    self.modified = modified
                    if modified:
                        self._tooltip.text = self.item_name + " (modified)"
                        self.marker_alpha = 1
                    else:
                        self._tooltip.text = self.item_name
                        self.marker_alpha = 0

            def to_widget(self, x, y):
                return self.grid.to_widget(x,y)

            def on_enter(self):
                from kivy.clock import Clock
                if getattr(self._tooltip,"parent",None):
                    self.remove_tooltip()
                Clock.schedule_once(self.display_tooltip,0)

            def on_leave(self):
                self.animation_tooltip_dismiss()

        class ApItemToggleIcon(ApItemIcon, EffectWidget):
            enabled: bool

            def __init__(self, grid, source, id, name, **kwargs):
                super().__init__(grid, id, name, **kwargs)
                img = ApAsyncImage(fit_mode="contain", source=source, **kwargs)
                self.add_widget(img)
                self.effects = [MonochromeEffect()]
                self.enabled = False

            def enable(self):
                if not self.enabled:
                    self.enabled = True
                    self.effects = []

            def disable(self):
                if self.enabled:
                    self.enabled = False
                    self.effects = [MonochromeEffect()]

            def on_press(self):
                if self.last_touch.button == 'left':
                    if not self.enabled:
                        self.manual_collect_callback(self.item_name)
                    elif self.enabled and self.modified:
                        self.manual_uncollect_callback(self.item_name)
                elif self.last_touch.button == 'right':
                    if self.enabled and self.modified:
                        self.manual_uncollect_callback(self.item_name)
                elif self.last_touch.button == 'middle':
                    self.manual_reset_callback(self.item_name)
                
                return super().on_press()

        class ApCounter(Label):
            pass

        class ApItemCounterIcon(ApItemIcon, RelativeLayout):
            amount: int = 0
            max: int = 1

            counter: ApCounter

            def __init__(self, grid, source, id, name, max, **kwargs):
                super().__init__(grid, id, name, **kwargs)
                self.max = max
                img = ApAsyncImage(fit_mode="contain", source=source, **kwargs)
                img.size = self.size
                self.add_widget(img)

                self.counter = ApCounter()
                self.add_widget(self.counter)

            def update(self, amount: int):
                self.amount = amount
                self.counter.text = str(amount)
                if amount == 0:
                    self.counter.color = get_ut_color('out_of_logic')
                elif amount >= self.max:
                    self.counter.color = get_ut_color('in_logic')
                else:
                    self.counter.color = get_ut_color('mixed_logic')

            def on_press(self):
                if self.last_touch.button == 'left':
                    if self.amount < self.max:
                        self.manual_collect_callback(self.item_name)
                elif self.last_touch.button == 'right':
                    if self.modified:
                        self.manual_uncollect_callback(self.item_name)
                elif self.last_touch.button == 'middle':
                    self.manual_reset_callback(self.item_name)
                
                return super().on_press()

        class ApItemProgressiveIcon(ApItemIcon, EffectWidget):
            amount: int = 0
            max: int = 1
            images: list[ApAsyncImage] = []

            def __init__(self, grid, sources, id, name, max, **kwargs):
                super().__init__(grid, id, name, **kwargs)
                self.max = max
                self.images = []
                for source in sources:
                    img = ApAsyncImage(fit_mode="contain", source=source, **kwargs)
                    self.images.append(img)
                self.add_widget(self.images[0])
                self.effects = [MonochromeEffect()]

            def update(self, amount: int):
                if self.amount != amount:
                    self.amount = amount
                    self.clear_widgets()

                    if amount == 0:
                        self.add_widget(self.images[0])
                        self.effects = [MonochromeEffect()]
                    elif amount - 1 >= len(self.images):
                        self.add_widget(self.images[-1])
                        self.effects = []
                    else:
                        self.add_widget(self.images[amount - 1])
                        self.effects = []

            def on_press(self):
                if self.last_touch.button == 'left':
                    if self.amount < self.max:
                        self.manual_collect_callback(self.item_name)
                elif self.last_touch.button == 'right':
                    if self.modified:
                        self.manual_uncollect_callback(self.item_name)
                elif self.last_touch.button == 'middle':
                    self.manual_reset_callback(self.item_name)
                
                return super().on_press()
            
        class ItemGrid():
            item_icons: list[ApItemIcon]

            def reset_grid(self):
                self.item_icons = []

            def init_grid(self, layout_id: str, layout_configs: list[ItemLayoutSection], ctx: TrackerGameContext, items: dict[str], vert: bool = True):
                item_tracker_groups: StackLayout = self.ids.get(layout_id)
                item_tracker_groups.clear_widgets()

                item_groups_lookup = Utils.persistent_load().get("groups_by_checksum", {}).get(ctx.checksums[ctx.game], {}).get(ctx.game, {}).get("item_name_groups", {})
                grids: dict[ItemLayoutSection, ApItemGrid] = {}

                for layout_config in layout_configs:
                    grids[layout_config] = ApItemGrid()

                itempool = ctx.tracker_core.multiworld.itempool

                added_items = set()

                for layout_config, grid in grids.items():

                    for item_group in layout_config.items:
                        items_to_add = [ item_group ]

                        if item_group in item_groups_lookup:
                            items_to_add = item_groups_lookup[item_group]

                        for item in items_to_add:
                            if item in added_items:
                                continue
                            pop_name = next((pop_name for pop_name, item_name in ctx.tracker_world.poptracker_item_mapping.items() if item_name == item), item)
                            if pop_name not in items.keys():
                                continue
                            pool_item = next((pool_item for pool_item in itempool if pool_item.name == item), None)
                            if pool_item == None:
                                continue

                            icon: ApItemToggleIcon | ApItemCounterIcon | None = None
                            if items[pop_name]["type"] == "toggle":
                                if "img" in items[pop_name].keys():
                                    icon = ApItemToggleIcon(size=layout_config.item_size,
                                                            grid=grid, id=pool_item.code, name=item,
                                                            source=f"{ctx.root_pack_path}/{items[pop_name]['img']}")
                            elif items[pop_name]["type"] == "consumable":
                                if "img" in items[pop_name].keys():
                                    occurences_in_pool = sum(pool_item.name == item for pool_item in itempool)
                                    icon = ApItemCounterIcon(size=layout_config.item_size,
                                                            grid=grid, id=pool_item.code, name=item,
                                                            source=f"{ctx.root_pack_path}/{items[pop_name]['img']}", max=occurences_in_pool)
                            elif items[pop_name]["type"] == "progressive":
                                if "stages" in items[pop_name].keys():
                                    occurences_in_pool = sum(pool_item.name == item for pool_item in itempool)
                                    sources: list[str] = []
                                    for stage in items[pop_name]["stages"]:
                                        if "img" in stage.keys():
                                            sources.append(f"{ctx.root_pack_path}/{stage['img']}")
                                    icon = ApItemProgressiveIcon(size=layout_config.item_size,
                                                                grid=grid, id=pool_item.code, name=item,
                                                                sources=sources, max=occurences_in_pool)
                            if icon:
                                icon.manual_collect_callback = ctx.manually_collect_item
                                icon.manual_uncollect_callback = ctx.manually_uncollect_item
                                icon.manual_reset_callback = ctx.manually_reset_item
                                self.item_icons.append(icon)
                                grid.add_widget(icon)
                                added_items.add(item)

                for layout_config, grid in grids.items():
                    if layout_config.orientation == "lr":
                        grid.orientation = "lr-tb"
                        grid.width = (layout_config.item_width + 4) * layout_config.cols + 12
                    else:
                        grid.orientation = "tb-lr"
                        grid.height = (layout_config.item_height + 4) * layout_config.rows + 12

                    if len(grid.children) > 0:
                        grid_container = BoxLayout(orientation='vertical', size_hint=(None, None))
                        header = ApItemGridHeader(text=layout_config.name)
                        
                        grid_container.add_widget(header)
                        grid_container.add_widget(grid)

                        item_tracker_groups.add_widget(grid_container)

                        grid.do_layout()
                        if layout_config.orientation == "lr":
                            grid.height = grid.minimum_height
                        else:
                            grid.width = grid.minimum_width
                        header.texture_update()
                        grid_container.do_layout()
                        grid_container.size = grid_container.minimum_size


                max_size = 0
                for grid_container in item_tracker_groups.children:
                    if vert:
                        if grid_container.width > max_size:
                            max_size = grid_container.width
                    else:
                        if grid_container.height > max_size:
                            max_size = grid_container.height

                if vert:
                    item_tracker_groups.parent.width = max_size
                else:
                    item_tracker_groups.parent.height = max_size
                
            def update_items(self, inventory: dict[any, int], manual_items: list[str]):
                for item_icon in self.item_icons:
                    collected = next((amount for inv_item, amount in inventory if inv_item == item_icon.item_name), 0)
                    manually_collected = next((manual_item for manual_item in manual_items if manual_item == item_icon.item_name), None) != None
                    if isinstance(item_icon, ApItemToggleIcon):
                        if collected > 0:
                            item_icon.enable()
                        else:
                            item_icon.disable()
                    elif isinstance(item_icon, ApItemCounterIcon):
                        item_icon.update(collected)
                    elif isinstance(item_icon, ApItemProgressiveIcon):
                        item_icon.update(collected)
                    item_icon.set_modified(manually_collected)

        class ItemTracker(BoxLayout, ItemGrid):
            def load_items(self, ctx: TrackerGameContext, items: dict[str]):
                self.reset_grid()
                if (ctx.tracker_world.item_page_item_layouts and len(ctx.tracker_world.item_page_item_layouts) > 0):
                    self.init_grid("item_tracker_full", ctx.tracker_world.item_page_item_layouts, ctx, items)

        class VisualTracker(BoxLayout, ItemGrid):
            location_icons: list[ApLocationIcon]

            def __init__(self):
                super().__init__()
                self.location_icons = []

            def load_coords(self, coords: dict[tuple, tuple[list[int], int | None]], defered_coords: dict[tuple, tuple[list[str], int | None]],
                            ldefered_coords: dict[tuple, tuple[list[str], int | None]], use_split, default_loc_size: int = 65) \
                    -> tuple[dict[int, list], dict[str, list], dict[str, list]]:
                for widget in self.ids.location_canvas.children:
                    widget.clear_widgets() #Hopefully get rid of tooltips... hope
                self.ids.location_canvas.clear_widgets()
                returnDict: dict[int, list] = defaultdict(list)
                deferredDict: dict[str, list] = defaultdict(list)
                ldeferredDict: dict[str, list] = defaultdict(list)
                for coord, (sections, size) in coords.items():
                    # https://discord.com/channels/731205301247803413/1170094879142051912/1272327822630977727
                    ap_location_class = APLocationSplit if use_split else APLocationMixed
                    loc_size = size if size is not None else default_loc_size
                    temp_loc = ap_location_class(sections, self.ids.tracker_map, pos=coord, size=(loc_size, loc_size))
                    self.ids.location_canvas.add_widget(temp_loc)
                    for location_id in sections:
                        returnDict[location_id].append(temp_loc)
                for coord, (sections, size) in defered_coords.items():
                    loc_size = size if size is not None else default_loc_size
                    temp_loc = ApLocationDeferred(sections, self.ids.tracker_map, True, pos=coord, size=(loc_size, loc_size))
                    self.ids.location_canvas.add_widget(temp_loc)
                    for entrance_name in sections:
                        deferredDict[entrance_name].append(temp_loc)
                for coord, (sections, size) in ldefered_coords.items():
                    loc_size = size if size is not None else default_loc_size
                    temp_loc = ApLocationDeferred(sections, self.ids.tracker_map, False, pos=coord, size=(loc_size, loc_size))
                    self.ids.location_canvas.add_widget(temp_loc)
                    for event_name in sections:
                        ldeferredDict[event_name].append(temp_loc)
                self.location_icons = []
                return returnDict, deferredDict, ldeferredDict

            def update_location_icon_widgets(self, ctx: TrackerGameContext, location_icons: list[tuple[int, int, str]]):
                #I could just clear all icon widgets and recreate them every time one changes, probably not a big performance loss tbh,
                #but reusing the existing widgets on changes and only adding/removing when necessary seems like the more proper way

                for i, (x, y, ref) in enumerate(location_icons):
                    if i < len(self.location_icons):
                        self.location_icons[i].source = f"{ctx.root_pack_path}/{ref}"
                        self.location_icons[i].pos = (x, y)
                    else:
                        location_icon = ApLocationIcon(source=f"{ctx.root_pack_path}/{ref}", pos=(x, y), size=(ctx.ui.loc_icon_size, ctx.ui.loc_icon_size))
                        self.ids.location_canvas.add_widget(location_icon)
                        self.location_icons.append(location_icon)

                if len(self.location_icons) > len(location_icons):
                    for icon in self.location_icons[len(location_icons):]:
                        self.ids.location_canvas.remove_widget(icon)
                    del self.location_icons[len(location_icons):]

            def load_items(self, ctx: TrackerGameContext, items: list):
                self.reset_grid()
                if (ctx.tracker_world.map_page_item_layouts_left and len(ctx.tracker_world.map_page_item_layouts_left) > 0):
                    self.init_grid("item_tracker_left", ctx.tracker_world.map_page_item_layouts_left, ctx, items)
                if (ctx.tracker_world.map_page_item_layouts_right and len(ctx.tracker_world.map_page_item_layouts_right) > 0):
                    self.init_grid("item_tracker_right", ctx.tracker_world.map_page_item_layouts_right, ctx, items)
                if (ctx.tracker_world.map_page_item_layouts_bottom and len(ctx.tracker_world.map_page_item_layouts_bottom) > 0):
                    self.init_grid("item_tracker_bottom", ctx.tracker_world.map_page_item_layouts_bottom, ctx, items, False)

            def recenter_view(self):
                if hasattr(self,"ids") and "tracker_map_container" in self.ids:
                    self.ids["tracker_map_container"].recenter_view() #This should work


        try:
            tracker = TrackerLayout(orientation="vertical")
            tracker_view = TrackerView()

            if self.tracker_core.something_has_gone_wrong:
                tracker_view.data.append({"text":"Something has gone VERY wrong, run /faris_asked for more info"})
                async def dont_connect(address=None): return #nothing but crimes here
                self.connect = dont_connect
                self.print_json([{"type":"color","color":"red","text":"Something has gone VERY wrong, run /faris_asked for more info"}])

            # Creates a header
            tracker_header = BoxLayout(orientation="horizontal", size_hint_y=None, height=dp(36))
            tracker_divider = MDDivider(size_hint_y=None, height=dp(1))
            self.tracker_total_locs_label = MDLabel(text="Locations: 0/0", halign="center")
            self.tracker_logic_locs_label = MDLabel(text="In Logic: 0", halign="center")
            self.tracker_glitched_locs_label = MDLabel(text=f"Glitched: [color={get_ut_color('glitched')}]0[/color]",  halign="center")
            self.tracker_hinted_locs_label = MDLabel(text=f"Hinted: [color={get_ut_color('hinted_in_logic')}]0[/color]", halign="center")
            self.tracker_go_mode_label = MDLabel(text=f"Go Mode: [color={get_ut_color('out_of_logic')}]No[/color]", halign="center")
            self.tracker_glitched_locs_label.markup = True
            self.tracker_hinted_locs_label.markup = True
            self.tracker_go_mode_label.markup = True
            tracker_header.add_widget(self.tracker_total_locs_label)
            tracker_header.add_widget(self.tracker_logic_locs_label)
            tracker_header.add_widget(self.tracker_glitched_locs_label)
            tracker_header.add_widget(self.tracker_hinted_locs_label)
            tracker_header.add_widget(self.tracker_go_mode_label)

            # Adds the tracker list at the bottom
            tracker.add_widget(tracker_header)
            tracker.add_widget(tracker_divider)
            tracker.add_widget(tracker_view)

            self.tracker_page = tracker_view
            self.location_icons = []

            map_content = VisualTracker()
            self.map_page_coords_func = map_content.load_coords
            self.item_page_funcs.append(map_content.load_items)

            item_content = ItemTracker()
            self.item_page_funcs.append(item_content.load_items)

            if self.gen_error is not None:
                for line in self.gen_error.split("\n"):
                    self.log_to_tab(line, False)

            manager.clear_path = self.clear_path #pipe forward the clearing of the GLP generated path
        except Exception as e:
            # TODO back compat, fail gracefully if a kivy app doesn't have our properties
            self.map_page_coords_func = lambda *args: {}
            self.item_page_funcs = []
            tb = traceback.format_exc()
            print(tb)
        manager.add_client_tab("Tracker Page", tracker)

        @staticmethod
        def set_map_tab(self, value, *args, map_content=map_content, test=[]):
            if value:
                if not test:
                    test.append(self.add_client_tab("Map Page", map_content))
                    self.ctx.map_page = map_content
            else:
                if test:
                    map_tab = test.pop()
                    self.remove_client_tab(map_tab)
                    map_tab.content.parent.remove_widget(map_tab.content)

        manager.apply_property(show_map=BooleanProperty(True))
        manager.fbind("show_map",set_map_tab)
        manager.show_map = False

        @staticmethod
        def set_item_tab(self, value, *args, item_content=item_content, test=[]):
            if value:
                if not test:
                    test.append(self.add_client_tab("Item Page", item_content))
                    self.ctx.item_page = item_content
            else:
                if test:
                    item_tab = test.pop()
                    self.remove_client_tab(item_tab)
                    item_tab.content.parent.remove_widget(item_tab.content)

        manager.apply_property(show_items=BooleanProperty(True))
        manager.fbind("show_items",set_item_tab)
        manager.show_items = False

    def manually_collect_item(self, item_name: str):
        self.tracker_core.manual_items.append(item_name)
        self.persist_seed_data()
        self.updateTracker()

    def manually_uncollect_item(self, item_name: str):
        if item_name in self.tracker_core.manual_items:
            self.tracker_core.manual_items.remove(item_name)
            self.persist_seed_data()
            self.updateTracker()

    def manually_reset_item(self, item_name: str):
        if item_name in self.tracker_core.manual_items:
            while(item_name in self.tracker_core.manual_items):
                self.tracker_core.manual_items.remove(item_name)
            self.persist_seed_data()
            self.updateTracker()

    def make_gui(self):
        ui = super().make_gui()  # before the kivy imports so kvui gets loaded first
        from kvui import HintLog, HintLabel, TooltipLabel
        from kivy.properties import StringProperty, NumericProperty, BooleanProperty
        from kivymd.uix.menu import MDDropdownMenu
        from kivy.metrics import dp
        from kivy.animation import Animation
        from kvui import ImageLoader
        try:
            from worlds.tracker_addons import UT_ADDONS_VERSION
        except ImportError:
            UT_ADDONS_VERSION = None

        class TrackerManager(ui):
            source = StringProperty("")
            loc_size = NumericProperty(20)
            loc_icon_size = NumericProperty(20)
            loc_border = NumericProperty(5)
            enable_map = BooleanProperty(False)
            current_map = StringProperty("")
            auto_tab = BooleanProperty(True)
            base_title = f"Tracker {UT_VERSION}{' Addons ' if UT_ADDONS_VERSION else ' '}{UT_ADDONS_VERSION if UT_ADDONS_VERSION else '' } for AP version"  # core appends ap version so this works

            def build(self):
                class TrackerHintLabel(HintLabel):
                    logic_text = StringProperty("")

                    def __init__(self, *args, **kwargs):
                        super().__init__(*args, **kwargs)
                        logic = TooltipLabel(
                            sort_key="finding",  # is lying to computer and player but fixing it will need core changes
                            text="", halign='center', valign='center', pos_hint={"center_y": 0.5},
                            )
                        self.add_widget(logic)

                        def set_text(_, value):
                            logic.text = value
                        self.bind(logic_text=set_text)

                    def refresh_view_attrs(self, rv, index, data):
                        super().refresh_view_attrs(rv, index, data)
                        if data["item"]["text"] == rv.header["item"]["text"]:
                            self.logic_text = "[u]In Logic[/u]"
                            return
                        ctx = ui.get_running_app().ctx
                        if "status" in data:
                            loc = data["status"]["hint"]["location"]
                            from NetUtils import HintStatus
                            found = data["status"]["hint"]["status"] == HintStatus.HINT_FOUND
                        else:
                            prefix = len("[color=00FF7F]")
                            suffix = len("[/color]")
                            loc_name = data["location"]["text"][prefix:-1*suffix]
                            loc = AutoWorld.AutoWorldRegister.world_types[ctx.game].location_name_to_id.get(loc_name)
                            found = "Not Found" not in data["found"]["text"]

                        in_logic = loc in ctx.tracker_core.locations_available
                        self.logic_text = rv.parser.handle_node({
                            "type": "color", "color": "green" if found else
                            "orange" if in_logic else "red",
                            "text": "Found" if found else "In Logic" if in_logic
                            else "Not Found"})

                def kv_post(self, base_widget):
                    self.viewclass = TrackerHintLabel
                HintLog.on_kv_post = kv_post

                container = super().build()
                self.ctx.build_gui(self)

                return container

            def update_hints(self):
                try:
                    if self.ctx.tracker_core.player_id and self.ctx.tracker_core.multiworld:
                        self.ctx.updateTracker()
                except Exception as e:
                    self.ctx.disconnected_intentionally = True
                    raise e
                return super().update_hints()

            def set_dropdown_items(self, menu: MDDropdownMenu, menu_items):
                menu.items = menu_items

                menu.set_menu_properties()
                menu.position = menu.adjust_position()
                if menu.width <= 100:
                    menu.width = dp(240)
                menu._tar_x, menu._tar_y = menu.get_target_pos()

                anim = Animation(
                    height=menu.target_height,
                    x=menu._tar_x,
                    y=menu._tar_y - menu.target_height,
                    scale_value_center=menu.caller.center,

                    duration=menu.hide_duration*2,
                    transition=menu.hide_transition,
                )
                anim.start(menu)

            def create_dropdown_menu_items(self, menu: MDDropdownMenu, groups: list[tuple[str, list]]):
                menu_items = []
                for group in groups:
                    if isinstance(group, str):
                        name = group
                        x = group
                        trailing_icon = ""
                    else:
                        name = group[0]
                        x = group[1]
                        if isinstance(x, list) and len(x) == 1 and isinstance(x[0], str) or isinstance(x, str):
                           trailing_icon = ""
                        else:
                           trailing_icon = "menu-right"
                    menu_items.append({"text": name, "trailing_icon": trailing_icon, "on_release": lambda menu=menu, x=x: self.map_dropdown_callback(menu, x)})
                return menu_items

            def open_map_dropdown(self, item):
                dropdown_menu = MDDropdownMenu(caller=item, hor_growth="right", ver_growth="down")
                if self.ctx.map_groups:
                    menu_items = self.create_dropdown_menu_items(dropdown_menu, self.ctx.map_groups)
                else:
                    menu_items = [
                        *[{"text": m["name"], "on_release": lambda i=i: self.map_dropdown_callback(dropdown_menu, i)} for i, m in enumerate(self.ctx.maps)]
                    ]
                dropdown_menu.items = menu_items
                dropdown_menu.open()

            def map_dropdown_callback(self, menu: MDDropdownMenu, group_item):
                if not isinstance(group_item, list):
                    self.ctx.load_map(group_item)
                    self.ctx.updateTracker()
                elif isinstance(group_item, list) and len(group_item) == 1 and isinstance(group_item[0], str):
                    self.ctx.load_map(group_item[0])
                    self.ctx.updateTracker()
                else:
                    menu_items = [{"text": "Return", "leading_icon": "menu-left", "on_release": lambda menu=menu, items=menu.items: self.set_dropdown_items(menu, items)}]
                    menu_items.extend(self.create_dropdown_menu_items(menu, group_item))

                    self.set_dropdown_items(menu, menu_items)

            def on_auto_tab_active(self, checkitem, value):
                self.ctx.auto_tab = value

        self.load_kv()
        return TrackerManager

    def load_kv(self):
        from kivy.lang import Builder
        import pkgutil
        from Utils import user_path

        data = pkgutil.get_data(TrackerWorld.__module__, "Tracker.kv").decode()
        Builder.load_string(data)
        user_file = user_path("data","user.kv")
        if os.path.exists(user_file):
            logging.info("loading user.kv into builder.")
            Builder.load_file(user_file)

    async def server_auth(self, password_requested: bool = False):
        if password_requested and not self.password:
            await super(TrackerGameContext, self).server_auth(password_requested)

        await self.get_username()
        if "Tracker" in self.tags:
            await self.send_connect(game="")
        else:
            await self.send_connect()

    def run_generator(self):
        self.tracker_core.run_generator(None, None)

    def on_package(self, cmd: str, args: dict):
        try:
            if cmd == "RoomInfo":
                self.seed_name = args["seed_name"]
            elif cmd == "Connected":
                self.game = args["slot_info"][str(args["slot"])][1]
                slot_name = args["slot_info"][str(args["slot"])][0]
                self.tracker_core.set_slot_params(self.game,self.slot,slot_name,self.team)
                connected_cls = AutoWorld.AutoWorldRegister.world_types.get(self.game)
                if connected_cls is None:
                    self.log_to_tab(f"Connected to World {self.game} but that world is not installed")
                    return
                if self.checksums[self.game] != connected_cls.get_data_package_data()["checksum"]:
                    logger.warning("*****\nWarning: the local datapackage for the connected game does not match the server's datapackage\n*****")
                    logger.error(f"Local checksum = {connected_cls.get_data_package_data()['checksum']} | remote checksum = {self.checksums[self.game]}")
                self.tracker_core.initalize_tracker_core(connected_cls,args["slot_data"])
                if self.tracker_core.tracker_disabled:
                    logger.error("World Author has requested UT be disabled on this world, please respect their decision")
                    logger.error("For more information, if available, see /faris_asked")
                    return
                if not self.tracker_core.multiworld:
                    logger.error("Internal generation failed, something has gone wrong")
                    logger.error("Run the /faris_asked command and post the results in the discord")
                    return #if this has failed we don't want to even try anything else
                self.load_seed_data()
                if self.ui is not None and hasattr(connected_cls, "tracker_world"):
                    self.tracker_world = UTMapTabData(self.slot, self.team, **getattr(connected_cls,"tracker_world",{}))
                elif self.ui is not None and hasattr(self.tracker_core.get_current_world(),"tracker_world"):
                    self.tracker_world = UTMapTabData(self.slot, self.team, **getattr(self.tracker_core.get_current_world(),"tracker_world",{}))
                else:
                    self.tracker_world = None
                if self.tracker_world:
                    self.load_pack()
                    if self.tracker_world:  # don't show the map if loading failed
                        self.enable_maps()
                    from Utils import is_frozen
                    
                    if "reload_pack" not in self.command_processor.commands or not self.command_processor.commands["reload_pack"] and (not self.tracker_world or not is_frozen()):
                        self.command_processor.commands["reload_pack"] = cmd_reload_pack
                self.defered_entrance_datastorage_keys = getattr(self.tracker_core.get_current_world(),"found_entrances_datastorage_key",None)
                from . import DeferredEntranceMode
                if self.defered_entrance_datastorage_keys and self.tracker_core.enforce_deferred_connections != DeferredEntranceMode.disabled:
                    if isinstance(self.defered_entrance_datastorage_keys,str):
                        self.defered_entrance_datastorage_keys = [self.defered_entrance_datastorage_keys]
                    self.defered_entrance_datastorage_keys = [key.format(player=self.slot, team=self.team) for key in self.defered_entrance_datastorage_keys]
                    self.defered_entrance_callback = getattr(self.tracker_core.get_current_world(),"reconnect_found_entrances",None)
                    if not self.defered_entrance_callback or not callable(self.defered_entrance_callback):
                        self.defered_entrance_callback = None
                        self.defered_entrance_datastorage_keys = []
                    else:
                        self.set_notify(*self.defered_entrance_datastorage_keys)
                        self.waiting_on_entrances = True
                else:
                    self.defered_entrance_datastorage_keys = []

                if not (self.items_handling & 0b010):
                    self.scout_checked_locations()

                if not self.quit_after_update:
                    self.updateTracker()
                else:
                    asyncio.create_task(wait_for_items(self),name="UT Delay function") #if we don't get new items, delay for a bit first
                self.watcher_task = asyncio.create_task(game_watcher(self), name="GameWatcher") #This shouldn't be needed, but technically
            elif cmd == 'RoomUpdate':
                if not (self.items_handling & 0b010):
                    self.scout_checked_locations()
                self.updateTracker()
            elif cmd == 'SetReply' or cmd == 'Retrieved':
                if self.ui is not None and self.tracker_world:
                    key = self.tracker_world.map_page_setting_key or f"{self.slot}_{self.team}_{UT_MAP_TAB_KEY}"
                    icon_key = self.tracker_world.location_setting_key
                    if "key" in args:
                        if args["key"] == key:
                            self.load_map(None)
                            self.updateTracker()
                        if args["key"] == icon_key:
                            self.update_location_icon_coords()
                    elif "keys" in args:
                        if icon_key in args["keys"]:
                            self.update_location_icon_coords()
                if self.defered_entrance_datastorage_keys:
                    if "key" in args and args["key"] in self.defered_entrance_datastorage_keys:
                        self.waiting_on_entrances = False
                        self.update_defered_entrances([args["key"]])
                    elif "keys" in args:
                        self.waiting_on_entrances = False
                        self.update_defered_entrances([key for key in self.defered_entrance_datastorage_keys if key in args["keys"]])
            elif cmd == 'LocationInfo':
                if not (self.items_handling & 0b010):
                    self.update_tracker_items()
                    self.updateTracker()
        except Exception as e:
            e.args = e.args+("This is likely a UT error, make sure you have the correct tracker.apworld version and no duplicates",
                             "Then try to reproduce with the debug launcher and post in the Discord channel")
            self.disconnected_intentionally = True
            raise e

    def update_location_icon_coords(self):
        icon_key = self.tracker_world.location_setting_key
        temp_rets = self.tracker_world.location_icon_coords(self.map_id,self.stored_data.get(icon_key, ""))

        self.location_icons.clear()
        if temp_rets:
            if type(temp_rets) != list: #If it's the old callback that just returns a single tuple, we just put it in a single item list
                temp_rets = [temp_rets]
            for temp_ret in temp_rets:
                (x,y,ref) = temp_ret #should be a 3-tuple
                if x >= 0 and y >= 0:
                    self.location_icons.append((x,y,ref))
        if self.map_page:
            self.map_page.update_location_icon_widgets(self, self.location_icons)
            

    def update_defered_entrances(self, keys: list[str]):
        if self.defered_entrance_callback and keys:
            for key in keys:
                self.defered_entrance_callback(key,self.stored_data.get(key,None))
            self.updateTracker()

    def disconnect_map(self):
            self.map_id = None
            self.root_pack_path = None
            self.coord_dict.clear()
            self.deferred_dict.clear()
            self.ldeferred_dict.clear()

    def enable_maps(self):
        if self.tracker_world:
            if self.tracker_world.map_page_maps and self.tracker_world.map_page_locations:
                self.ui.show_map = True
            if self.tracker_world.item_page_items and self.tracker_world.item_page_item_layouts:
                self.ui.show_items = True
            if self.tracker_world.map_page_index:
                key = self.tracker_world.map_page_setting_key or f"{self.slot}_{self.team}_{UT_MAP_TAB_KEY}"
                self.set_notify(key)
            icon_key = self.tracker_world.location_setting_key
            if icon_key:
                self.set_notify(icon_key)
            if "load_map" not in self.command_processor.commands or not self.command_processor.commands["load_map"]:
                self.command_processor.commands["load_map"] = cmd_load_map
            if "list_maps" not in self.command_processor.commands or not self.command_processor.commands["list_maps"]:
                self.command_processor.commands["list_maps"] = cmd_list_maps

    async def disconnect(self, allow_autoreconnect: bool = False):
        if "Tracker" in self.tags:
            self.game = ""
            self.seed_name = None
            if self.ui:
                self.ui.show_map = False
                self.ui.show_items = False
            if self.tracker_world:
                if "load_map" in self.command_processor.commands:
                    del self.command_processor.commands["load_map"]
                if "list_maps" in self.command_processor.commands:
                    del self.command_processor.commands["list_maps"]
                if "reload_pack" in self.command_processor.commands:
                    del self.command_processor.commands["reload_pack"]
                self.disconnect_map()
            self.tracker_world = None
            self.defered_entrance_callback = None
            self.defered_entrance_datastorage_keys = []
            self.logical_path_entrances = []
            self.set_page("Connect to a slot to start tracking!")
            if hasattr(self, "tracker_total_locs_label"):
                self.tracker_total_locs_label.text = f"Locations: 0/0"
            if hasattr(self, "tracker_logic_locs_label"):
                self.tracker_logic_locs_label.text = f"In Logic: 0"
            if hasattr(self, "tracker_glitched_locs_label"):
                self.tracker_glitched_locs_label.text = f"Glitched: [color={get_ut_color('glitched')}]0[/color]"
            if hasattr(self, "tracker_hinted_locs_label"):
                self.tracker_hinted_locs_label.text = f"Hinted: [color={get_ut_color('hinted_in_logic')}]0[/color]"
            if hasattr(self, "tracker_go_mode_label"):
                self.tracker_go_mode_label.text = f"Go Mode: [color={get_ut_color('out_of_logic')}]No[/color]"
            self.tracker_core.disconnect()
        self.local_items.clear()

        await super().disconnect(allow_autoreconnect)

    @property
    def _persistence_enabled(self) -> bool:
        return (
            TrackerWorld.settings.save_entered_commands
            and self.seed_name is not None
            and self.slot is not None
            and self.team is not None
        )

    @property
    def _persistent_key(self) -> str:
        return f"{self.seed_name}:{self.team}:{self.slot}"

    def load_seed_data(self) -> None:
        if not self._persistence_enabled:
            return
        data = persistent_load().get("universal_tracker", {}).get(self._persistent_key, {})
        if ignored_locations := data.get("ignored_locations"):
            self.tracker_core.ignored_locations = set(ignored_locations)
        if manual_items := data.get("manual_items"):
            self.tracker_core.manual_items = manual_items

    def persist_seed_data(self) -> None:
        if not self._persistence_enabled:
            return
        data = {
            "ignored_locations": sorted(self.tracker_core.ignored_locations),
            "manual_items": self.tracker_core.manual_items,
        }
        persistent_store("universal_tracker", self._persistent_key, data)

    def get_help_text(self) -> str:
        import inspect
        current_world = self.tracker_core.get_current_world()
        if not current_world:
            return ""
        nl = "\n"  # py 3.11 compat
        sReturn = ""
        if hasattr(current_world,"explain_rule"):
            docstring = inspect.getdoc(current_world.explain_rule)
            if docstring:
                sReturn += f"explain overrides:{nl}    {f'{nl}    '.join(docstring.split(nl))}"
        if hasattr(current_world,"get_logical_path"):
            docstring = inspect.getdoc(current_world.get_logical_path)
            if docstring:
                if sReturn:
                    sReturn += "\n"
                sReturn += f"get_logical_path overrides:{nl}    {f'{nl}    '.join(docstring.split(nl))}"

        return sReturn

    def clear_path(self):
        self.logical_path_entrances.clear()
        self.updateTracker() # Refresh the entrance colors the lazy way


def load_json(pack, path):
    import pkgutil
    from io import StringIO
    from .jsonc import parse
    data = pkgutil.get_data(pack, path)
    if data is None:
        raise FileNotFoundError(f"{path} didn't give me data")
    return parse(StringIO(data.decode('utf-8-sig'),newline=None).read(),name=path)


def load_json_zip(pack, path):
    from .jsonc import parse
    import zipfile
    from io import StringIO
    with zipfile.ZipFile(pack) as parentFile:
        with parentFile.open(path) as childFile:
            return parse(StringIO(childFile.read().decode('utf-8-sig'),newline=None).read(), name=path)

def explain_more(ctx: TrackerGameContext, argument: str):
    if ctx.tracker_core.player_id is None or ctx.tracker_core.multiworld is None:
        logger.error("Player YAML not installed of Generator failed")
        ctx.set_page(f"Check Player YAMLs for error; Tracker {UT_VERSION} for AP version {__version__}")
        return
    current_world = ctx.tracker_core.get_current_world()
    assert current_world
    state = ctx.updateTracker().state
    if not state: return

    if hasattr(current_world, "explain_more"):
        returned_json = current_world.explain_more(argument, state)
        if returned_json:
            if isinstance(returned_json,list) and not isinstance(returned_json[0],list):
                ctx.print_json(returned_json)
            else:
                for message in returned_json:
                    ctx.print_json(message)
            return
        logger.info("Nothing to explain")
    logger.error("Current world to track doesn't support command /explain_more")


def explain(ctx: TrackerGameContext, dest_name: str):
    if ctx.tracker_core.player_id is None or ctx.tracker_core.multiworld is None:
        logger.error("Player YAML not installed or Generator failed")
        ctx.set_page(f"Check Player YAMLs for error; Tracker {UT_VERSION} for AP version {__version__}")
        return
    current_world = ctx.tracker_core.get_current_world()
    assert current_world
    tracker_struct = ctx.updateTracker()
    state = tracker_struct.state
    if not state: return

    if hasattr(current_world,"explain_rule"):
        returned_json = current_world.explain_rule(dest_name,state)
        if returned_json:
            if isinstance(returned_json,list) and not isinstance(returned_json[0],list):
                ctx.print_json(returned_json)
            else:
                for message in returned_json:
                    ctx.print_json(message)
            return
        elif tracker_struct.glitches_state is not None: #if this is None don't bother
            returned_json = current_world.explain_rule(dest_name,tracker_struct.glitches_state)
            if returned_json:
                if isinstance(returned_json,list) and not isinstance(returned_json[0],list):
                    ctx.print_json(returned_json)
                else:
                    for message in returned_json:
                        ctx.print_json(message)
                return

    from Utils import get_intended_text
    location_names = set(ctx.tracker_core.multiworld.regions.location_cache[ctx.tracker_core.player_id])
    region_names = set(ctx.tracker_core.multiworld.regions.region_cache[ctx.tracker_core.player_id])
    entrance_names = set(ctx.tracker_core.multiworld.regions.entrance_cache[ctx.tracker_core.player_id])
    result, usable, response = get_intended_text(dest_name, location_names.union(region_names).union(entrance_names))
    if not usable:
        logger.error(response)
        return
    dest_name = result
    parent_region = None
    location = None
    fallthrough = False
    if dest_name in location_names:
        if dest_name in current_world.location_name_to_id and current_world.location_name_to_id[dest_name] not in ctx.server_locations:
            logger.error("Location not found")
            return
        location = ctx.tracker_core.multiworld.get_location(dest_name, ctx.tracker_core.player_id)
        if tracker_struct.glitches_state and location.can_reach(tracker_struct.glitches_state) and not location.can_reach(state):
            state = tracker_struct.glitches_state
            ctx.print_json([{"type":"text","text":"using "},{"type":"color","color":"yellow","text":"Glitches:"}])
        if hasattr(current_world, "explain_spot"): # get_logical_path location override
            returned_json = current_world.explain_spot(location,state)
            if returned_json:
                if isinstance(returned_json,list) and not isinstance(returned_json[0],list):
                    ctx.print_json(returned_json)
                else:
                    for message in returned_json:
                        ctx.print_json(message)
                parent_region = location.parent_region
                fallthrough = True
        if not fallthrough:
            if hasattr(location.access_rule,"explain_json"):
                ctx.print_json(location.access_rule.explain_json(state))
            elif location.access_rule is Location.access_rule:
                logger.info("Location has a default access rule")
            else:
                logger.info("Location doesn't have a rule that supports explanation")
            parent_region = location.parent_region
    elif dest_name in region_names:
        parent_region = ctx.tracker_core.multiworld.get_region(dest_name,ctx.tracker_core.player_id)
        if tracker_struct.glitches_state and parent_region.can_reach(tracker_struct.glitches_state) and not parent_region.can_reach(state):
            state = tracker_struct.glitches_state
            ctx.print_json([{"type":"text","text":"using "},{"type":"color","color":"yellow","text":"Glitches:"}])
    elif dest_name in entrance_names:
        location = ctx.tracker_core.multiworld.get_entrance(dest_name, ctx.tracker_core.player_id)
        if tracker_struct.glitches_state and location.can_reach(tracker_struct.glitches_state) and not location.can_reach(state):
            state = tracker_struct.glitches_state
            ctx.print_json([{"type":"text","text":"using "},{"type":"color","color":"yellow","text":"Glitches:"}])
        if hasattr(current_world, "explain_path"):
            returned_json = current_world.explain_path(location,state)
            if returned_json:
                if isinstance(returned_json,list) and not isinstance(returned_json[0],list):
                    ctx.print_json(returned_json)
                else:
                    for message in returned_json:
                        ctx.print_json(message)
                parent_region = location.parent_region
                fallthrough = True
        if not fallthrough:
            if hasattr(location.access_rule,"explain_json"):
                ctx.print_json(location.access_rule.explain_json(state))
            elif location.access_rule is Entrance.access_rule:
                logger.info("Entrance has a default access rule")
            else:
                logger.info("Entrance doesn't have a rule that supports explanation")
            parent_region = location.parent_region
    else:
        logger.error(response)
        return
    if parent_region:
        if location:
            logger.info(f"Parent region ({parent_region.name})")
        for entrance in parent_region.entrances:
            if entrance.parent_region:
                if hasattr(entrance.access_rule,"explain_json"):
                    returned_json:list[JSONMessagePart] = [
                        {"type":"color","text":f"{entrance.parent_region.name} ","color":"yellow"},
                        {"type":"color","text":f"({entrance.parent_region.can_reach(state)})","color":("green" if entrance.parent_region.can_reach(state) else "red")},
                        {"type":"text","text": f" via "},
                        {"type":"color","text": entrance.name, "color":"blue"},
                        {"type":"color","text":f" ({entrance.access_rule(state)})","color":("green" if entrance.access_rule(state) else "red")},
                        {"type":"text","text":" : "}
                    ]
                    returned_json.extend(entrance.access_rule.explain_json(state))
                    ctx.print_json(returned_json)
                else:
                    ctx.print_json([
                        {"type":"color","text":f"{entrance.parent_region.name} ","color":"yellow"},
                        {"type":"color","text":f"({entrance.parent_region.can_reach(state)})","color":("green" if entrance.parent_region.can_reach(state) else "red")},
                        {"type":"text","text": f" via "},
                        {"type":"color","text": entrance.name, "color":"blue"},
                        {"type":"text","text":" : "},
                        {"type":"color","text":f" ({entrance.access_rule(state)})","color":("green" if entrance.access_rule(state) else "red")}
                    ])


def get_logical_path(ctx: TrackerGameContext, dest_name: str):
    if ctx.tracker_core.player_id is None or ctx.tracker_core.multiworld is None:
        logger.error("Player YAML not installed or Generator failed")
        ctx.set_page(f"Check Player YAMLs for error; Tracker {UT_VERSION} for AP version {__version__}")
        return
    if not ctx.ui:
        logger.error("No UI, i'm not converting this back to prints, sorry")
        return
    relevent_region = None
    relevent_location = None
    relevent_entrance = None
    tracker_struct = ctx.updateTracker()
    state = None
    current_world = ctx.tracker_core.get_current_world()
    assert current_world

    if hasattr(current_world,"get_logical_path"):
        state = tracker_struct.state
        returned_json = current_world.get_logical_path(dest_name,state)
        if returned_json:
            if isinstance(returned_json,list) and not isinstance(returned_json[0],list):
                ctx.print_json(returned_json)
            else:
                for message in returned_json:
                    ctx.print_json(message)
            return
        elif tracker_struct.glitches_state is not None: #if this is None don't bother
            returned_json = current_world.get_logical_path(dest_name,tracker_struct.glitches_state)
            if returned_json:
                if isinstance(returned_json,list) and not isinstance(returned_json[0],list):
                    ctx.print_json(returned_json)
                else:
                    for message in returned_json:
                        ctx.print_json(message)
                return

    from Utils import get_intended_text
    location_names = set(ctx.tracker_core.multiworld.regions.location_cache[ctx.tracker_core.player_id])
    region_names = set(ctx.tracker_core.multiworld.regions.region_cache[ctx.tracker_core.player_id])
    entrance_names = set(ctx.tracker_core.multiworld.regions.entrance_cache[ctx.tracker_core.player_id])
    result, usable, response = get_intended_text(dest_name, location_names.union(region_names).union(entrance_names))
    if not usable:
        logger.error(response)
        return
    dest_name = result
    if dest_name in location_names:
        location = current_world.get_location(dest_name)
        state = tracker_struct.state
        if not state: return
        if location.can_reach(state):
            relevent_region = location.parent_region
            relevent_location = location
        elif tracker_struct.glitches_state and location.can_reach(tracker_struct.glitches_state):
            relevent_region = location.parent_region
            relevent_location = location
            state = tracker_struct.glitches_state
            ctx.print_json([{"type":"text","text":"using "},{"type":"color","color":"yellow","text":"Glitches:"}])
    elif dest_name in region_names:
        relevent_region = current_world.get_region(dest_name)
        state = tracker_struct.state
        if not state: return
        if relevent_region.can_reach(state):
            pass #it's easier to write this stack like this
        elif tracker_struct.glitches_state and relevent_region.can_reach(tracker_struct.glitches_state):
            state = tracker_struct.glitches_state
            ctx.print_json([{"type":"text","text":"using "},{"type":"color","color":"yellow","text":"Glitches:"}])
        else: #all else fails, we need to give up
            relevent_region = None
    elif dest_name in entrance_names:
        entrance = current_world.get_entrance(dest_name)
        state = tracker_struct.state
        if not state: return
        if not entrance.parent_region: return
        if entrance.can_reach(state):
            relevent_region = entrance.parent_region
            relevent_entrance = entrance
        elif tracker_struct.glitches_state and entrance.can_reach(tracker_struct.glitches_state):
            relevent_region = entrance.parent_region
            relevent_entrance = entrance
            state = tracker_struct.glitches_state
            ctx.print_json([{"type":"text","text":"using "},{"type":"color","color":"yellow","text":"Glitches:"}])
    else:
        logger.error(response)
        return
    if state:
        if relevent_region:

            ctx.logical_path_entrances.clear()

            # stolen from core
            from BaseClasses import Region
            from typing import Tuple, Iterator
            from itertools import zip_longest

            def flist_to_iter(path_value) -> Iterator[str]:
                while path_value:
                    region_or_entrance, path_value = path_value
                    yield region_or_entrance

            def get_path(state: CollectionState, region: Region) -> list[Union[Tuple[str, str], Tuple[str, None]]]:
                reversed_path_as_flist = state.path.get(region, (str(region), None))
                string_path_flat = reversed(list(map(str, flist_to_iter(reversed_path_as_flist))))
                # Now we combine the flat string list into (region, exit) pairs
                pathsiter = iter(string_path_flat)
                pathpairs = zip_longest(pathsiter, pathsiter)
                return list(pathpairs)

            paths = get_path(state=state, region=relevent_region)
            for k, v in paths:
                if v:
                    ent = current_world.get_entrance(v)
                    ctx.logical_path_entrances.append(v)
                    if hasattr(current_world,"explain_path"):
                        returned_json = current_world.explain_path(ent,state)
                        if returned_json is None:
                            continue
                        if returned_json:
                            if isinstance(returned_json,list) and not isinstance(returned_json[0],list):
                                ctx.print_json(returned_json)
                            else:
                                for message in returned_json:
                                    ctx.print_json(message)
                            continue
                    returned_json = [{"type":"color","color":"blue","text":v}]
                    if hasattr(ent.access_rule,"explain_json"):
                        returned_json.append({"type":"text","text":":\n    "})
                        returned_json.extend(ent.access_rule.explain_json(state))
                    ctx.print_json(returned_json)
            if relevent_location:
                if hasattr(current_world,"explain_spot"):
                    returned_json = current_world.explain_spot(relevent_location,state)
                    if returned_json:
                        if isinstance(returned_json,list) and not isinstance(returned_json[0],list):
                            ctx.print_json(returned_json)
                        else:
                            for message in returned_json:
                                ctx.print_json(message)
                        return
                returned_json = [{"type":"text","text":"->"},{"type":"color","color":"green","text":relevent_location.name}]
                if hasattr(relevent_location.access_rule,"explain_json"):
                    returned_json.append({"type":"text","text":":\n    "})
                    returned_json.extend(relevent_location.access_rule.explain_json(state))
                ctx.print_json(returned_json)
            if relevent_entrance:
                if hasattr(current_world, "explain_path"):
                    returned_json = current_world.explain_path(relevent_entrance,state)
                    if returned_json:
                        if isinstance(returned_json,list) and not isinstance(returned_json[0],list):
                            ctx.print_json(returned_json)
                        else:
                            for message in returned_json:
                                ctx.print_json(message)
                        return
                returned_json = [{"type":"text","text":"->"},{"type":"color","color":"blue","text":relevent_entrance.name}]
                if hasattr(relevent_entrance.access_rule,"explain_json"):
                    returned_json.append({"type":"text","text":":\n    "})
                    returned_json.extend(relevent_entrance.access_rule.explain_json(state))
                ctx.print_json(returned_json)
            ctx.updateTracker() #Lazy way to update the colors of the path entrances
        else:
            logger.info(f"{dest_name} not in logic")

async def game_watcher(ctx: TrackerGameContext) -> None:
    while not ctx.exit_event.is_set():
        try:
            await asyncio.wait_for(ctx.watcher_event.wait(), 0.125)
        except asyncio.TimeoutError:
            continue
        ctx.watcher_event.clear()
        try:
            ctx.updateTracker()
        except Exception as e:
            tb = traceback.format_exc()
            print(tb)
            logger.error("".join(traceback.format_exception_only(sys.exception())))
            raise e

async def wait_for_items(ctx: TrackerGameContext)-> None:
    try:
        await asyncio.wait_for(ctx.watcher_event.wait(), 0.125)
    except asyncio.TimeoutError:
        ctx.updateTracker() #if it timed out, we need to manually trigger this
        #if it didn't, then game_watcher will handle it

async def main(args):
    ctx = TrackerGameContext(args.connect, args.password, print_count=args.count, print_list=args.list)
    ctx.auth = args.name
    ctx.server_task = asyncio.create_task(server_loop(ctx), name="server loop")
    ctx.run_generator()

    if gui_enabled:
        ctx.run_gui()
    ctx.run_cli()

    await ctx.exit_event.wait()
    await ctx.shutdown()


def launch(*args):
    parser = get_base_parser(description="Gameless Archipelago Client, for text interfacing.")
    parser.add_argument('--name', default=None, help="Slot Name to connect as.")
    if sys.stdout:  # If terminal output exists, offer gui-less mode
        parser.add_argument('--count', default=False, action='store_true', help="just return a count of in logic checks")
        parser.add_argument('--list', default=False, action='store_true', help="just return a list of in logic checks")
    parser.add_argument("url", nargs="?", help="Archipelago connection url")
    args = handle_url_arg(parser.parse_args(args))

    if args.nogui and (args.count or args.list):
        if not args.name or not args.connect:
            logger.error("You need a valid URL when running in CLI mode")
            return
        from logging import ERROR
        logger.setLevel(ERROR)

    asyncio.run(main(args))

def updateTracker(ctx: TrackerGameContext):
    return ctx.updateTracker()

if __name__ == "__main__":
    launch(*sys.argv[1:])
