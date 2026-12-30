from typing import List, Counter

from worlds.AutoWorld import World, WebWorld
from BaseClasses import Region, Location, Item, ItemClassification, MultiWorld, CollectionState, LocationProgressType
from Options import Accessibility, OptionError

from .options import ItemJailOptions, MAX_LOCS

ITEMS = {"Some random junk": 1}
LOCATIONS = {f"Jailcell {i}":i for i in range(1,MAX_LOCS)}


class ItemJailWebworld(WebWorld):
    theme="ocean"

class ItemJailItem(Item):
    game = "Item Jail"

class ItemJailLocation(Location):
    game = "Item Jail"

class ItemJailWorld(World):
    """
    A Stupid crime to steal your items for people who hate logic
    but don't want to do no-logic
    """

    game = "Item Jail"
    web = ItemJailWebworld()
    options_dataclass = ItemJailOptions
    options: ItemJailOptions
    location_name_to_id = LOCATIONS
    item_name_to_id = ITEMS
    origin_region_name = "Menu"

    #UT Compatibility flag :)
    ut_meta_world = True

    def generate_early(self):
        if self.options.accessibility.value == Accessibility.option_full:
            self.options.accessibility.value = Accessibility.option_minimal

    def create_regions(self) -> None:
        menu = Region("Menu",self.player,self.multiworld)
        jail = Region("Jail",self.player,self.multiworld)
        if self.options.accessibility == Accessibility.option_full:
            menu.connect(jail)
        jail.add_locations({l:i for l, i in LOCATIONS.items() if i <= self.options.number_of_stolen_items.value})
        self.multiworld.regions.extend([menu,jail])
        self.multiworld.completion_condition[self.player] = lambda state: True

    def create_items(self) -> None:
        itempool:list[Item] = []
        for _ in range(self.options.number_of_stolen_items.value):
            itempool.append(self.create_item("Some random junk"))
        self.multiworld.itempool.extend(itempool)

    def create_item(self, name: str) -> ItemJailItem:
        return ItemJailItem("Some random junk",ItemClassification.filler,1,self.player)

    def get_filler_item_name(self) -> str:
        return "Some random junk"

    @classmethod
    def stage_generate_basic(cls, multiworld: MultiWorld):
        from rule_builder.rules import True_
        jail_worlds: tuple[ItemJailWorld,...] = tuple(world for slot, world in multiworld.worlds.items() if world.game == cls.game and type(world) == ItemJailWorld)
        reverse_names = {name: slot for slot, name in multiworld.player_name.items()}

        for world in jail_worlds:
            #Entrances
            for target, entrances in world.options.entrance_rules.items():
                if target in reverse_names:
                    target_world = multiworld.worlds[reverse_names[target]]
                    for entrance, rule in entrances.items():
                        if entrance in multiworld.regions.entrance_cache[reverse_names[target]]:
                            if rule: #check if it's an empty dict
                                target_world.set_rule(target_world.get_entrance(entrance),target_world.rule_from_dict(rule))
                            else:
                                target_world.set_rule(target_world.get_entrance(entrance),True_())
            #Locations
            for target, locations in world.options.location_rules.items():
                if target in reverse_names:
                    target_world = multiworld.worlds[reverse_names[target]]
                    for location, rule in locations.items():
                        if location in multiworld.regions.location_cache[reverse_names[target]]:
                            if rule: #check if it's an empty dict
                                target_world.set_rule(target_world.get_location(location),target_world.rule_from_dict(rule))
                            else:
                                target_world.set_rule(target_world.get_location(location),True_())


    @classmethod
    def stage_fill_hook(
            cls, multiworld: MultiWorld,
            progitempool: List[Item],
            usefulitempool: List[Item],
            filleritempool: List[Item],
            fill_locations: List[Location]
            ) -> None:
        jail_worlds: tuple[ItemJailWorld,...] = tuple(world for slot, world in multiworld.worlds.items() if world.game == cls.game and type(world) == ItemJailWorld)
        blacklisted_slots: set[str] = {key for world in jail_worlds for key, value in world.options.black_list.items() if len(value) == 0}
        minimal_worlds = tuple(world for slot, world in multiworld.worlds.items() if world.options.accessibility == Accessibility.option_minimal and world not in jail_worlds and world.player_name not in blacklisted_slots)
        minimal_players = tuple(world.player for world in minimal_worlds)
        item_pools = {world.player_name:world.item_name_groups for world in multiworld.worlds.values()}
        safe_prog_items = [item for item in progitempool if item.player in minimal_players]
        multiworld.random.shuffle(safe_prog_items) #Shuffle them to remove any sorting people might have done
        #It's a copy so it's fine

        def get_partial_state(multiworld:MultiWorld, forbid: Counter[Item]) -> CollectionState:
            state = CollectionState(multiworld)
            for item in progitempool:
                if item not in forbid:
                    state.collect(item, True)
                else:
                    forbid[item] -= 1
            state.sweep_for_advancements()
            return state

        total_jailed_items = sum(world.options.number_of_stolen_items.value for world in jail_worlds)
        jailed_items:list[Item] = []

        for world in jail_worlds:
            for slot, pool in world.options.white_list.items():
                if slot in [w.player_name for w in minimal_worlds]:
                    temp_pool = [i for i in safe_prog_items if multiworld.player_name[i.player] == slot and i.name in pool.keys()]
                    all_pool = [i for i in safe_prog_items if multiworld.player_name[i.player] == slot]
                    for item, quant in pool.items():
                        if slot in item_pools and item in item_pools[slot]:
                            temp_pool_again = [i for i in all_pool if i.name in item_pools[slot][item]]
                        else:
                            temp_pool_again = [i for i in temp_pool if i.name == item]
                        if len(temp_pool_again) > quant:
                            temp_pool_again = temp_pool_again[:quant]
                        jailed_items.extend(temp_pool_again)
                        for temp_item in temp_pool_again:
                            safe_prog_items[:] = [i for i in safe_prog_items if i is not temp_item]
            for slot, pool in world.options.black_list.items(): #Same thing but we don't add to jailed
                if slot in [w.player_name for w in minimal_worlds]:
                    temp_pool = [i for i in safe_prog_items if multiworld.player_name[i.player] == slot and i.name in pool.keys()]
                    for item, quant in pool.items():
                        if slot in item_pools and item in item_pools[slot]:
                            temp_pool_again = [i for i in temp_pool if i.name in item_pools[slot][item]]
                        else:
                            temp_pool_again = [i for i in temp_pool if i.name == item]
                        if len(temp_pool_again) > quant:
                            temp_pool_again = temp_pool_again[:quant]
                        for temp_item in temp_pool_again:
                            safe_prog_items[:] = [i for i in safe_prog_items if i is not temp_item]


        forbid = Counter(jailed_items)
        state = get_partial_state(multiworld,forbid)
        if any(not world(state) for slot,world in multiworld.completion_condition.items()):
            raise OptionError("White list makes the game unbeatable")

        prio_locations = [loc for player in minimal_players for loc in multiworld.get_locations(player) if loc.progress_type == LocationProgressType.PRIORITY]

        def all_games_accesable(multiworld: MultiWorld, state: CollectionState):
            for slot, completion in multiworld.completion_condition.items():
                if not completion(state):
                    return False
            for loc in prio_locations:
                if not loc.can_reach(state):
                    return False
            return True

        while len(safe_prog_items) > 0 and len(jailed_items) < total_jailed_items:
            candidate = safe_prog_items.pop()
            forbid = Counter(jailed_items)
            forbid[candidate] += 1
            state = get_partial_state(multiworld,forbid)
            if all_games_accesable(multiworld,state):
                jailed_items.append(candidate)

        empty_locations:List[Location] = []
        for world in jail_worlds:
            empty_locations.extend([loc for loc in world.get_locations() if loc.address is not None and loc.item is None])

        for loc in empty_locations:
            if len(jailed_items) == 0:
                print("Ended early")
                break #Quit early
            item = jailed_items.pop()
            progitempool[:] = [i for i in progitempool if i is not item]
            fill_locations.remove(loc)
            loc.place_locked_item(item)

        empty_locations = [loc for loc in empty_locations if loc.item is None]
        if empty_locations:
            #Somehow they didn't have enough prog to steal, time to grab useful!
            extra_targets = tuple(world.player for slot, world in multiworld.worlds.items() if world not in jail_worlds and world not in minimal_worlds and world.player_name not in blacklisted_slots)
            safe_useful_items = [item for item in usefulitempool if item.player in minimal_players or item.player in extra_targets]
            multiworld.random.shuffle(safe_useful_items)
            #Actually safe because useful can't be used for rules! (hopefully)
            for loc in empty_locations:
                if len(safe_useful_items) == 0:
                    print("Ended *really* early")
                    break
                item = safe_useful_items.pop()
                usefulitempool[:] = [i for i in usefulitempool if i is not item]
                fill_locations.remove(loc)
                loc.place_locked_item(item)



