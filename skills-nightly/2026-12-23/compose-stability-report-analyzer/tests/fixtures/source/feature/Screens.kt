package id.warungrasa.menu
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.*
import id.warungrasa.ds.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import id.warungrasa.domain.*
import java.time.LocalDate
import kotlinx.collections.immutable.ImmutableList

@Composable fun MenuScreen(viewModel: MenuViewModel, actions: CartActions, modifier: Modifier = Modifier) {
  val s = viewModel.state ?: return
  Column(modifier) { CartHeader(s); MenuList(s.items, onAdd = { actions.add(it) }); CourierCard(Courier("Budi", "B 1"), {}) }
}
@Composable fun CartHeader(state: CartUiState, modifier: Modifier = Modifier) { Text(state.note ?: "", modifier) }
@Composable fun MenuList(items: List<MenuItem>, onAdd: (Long) -> Unit, modifier: Modifier = Modifier, state: LazyListState = rememberLazyListState()) {
  LazyColumn(modifier, state) { items(items) { MenuRow(it, onAdd) } }
}
@Composable fun MenuRow(item: MenuItem, onAdd: (Long) -> Unit) { Tap(item.name) { onAdd(item.id) } }
@Composable fun FilterBar(filter: FilterUiState, onEvent: (MenuEvent) -> Unit) { Tap(filter.query) { onEvent(MenuEvent.Refresh) } }
@Composable fun CourierCard(courier: Courier, onCall: () -> Unit) { Tap(courier.name) { onCall() } }
@Composable fun DeliveryDate(date: LocalDate) { Text(date.toString()) }
@Composable fun BadgeChip(badge: Badge, tags: ImmutableList<String>, promo: Promo) { Text(badge.label + tags.size + promo.percent) }
@Composable fun <T> PagedBox(paged: Paged<T>, content: @Composable (T) -> Unit) { content(paged.value) }
@Composable fun OrderFooter(summary: OrderSummary, unusedList: List<String>) { Text(summary.header) }
@Composable fun ColumnScope.Spacer2(weights: Map<String, Int>) { Text("" + weights.size) }
@Composable fun rememberTotal(items: List<MenuItem>): Long = remember(items) { items.map { it.price.amount }.sum() }
@Composable @NonRestartableComposable fun Thin(items: List<String>) { Text("${items.size}") }
@Composable @NonSkippableComposable fun Clock(label: String) { Text(label) }
@Composable @ReadOnlyComposable fun currentLabel(): String = "x"
@Composable inline fun Wrap(content: @Composable () -> Unit) { content() }
@Composable fun MenuEventList(events: Collection<MenuEvent>, repo: MenuRepository, defaultQty: Int = events.size) { Text("$defaultQty$repo") }
class Host(val names: MutableList<String>) { @Composable fun Body(text: String) { Text(text + names.size) } }
