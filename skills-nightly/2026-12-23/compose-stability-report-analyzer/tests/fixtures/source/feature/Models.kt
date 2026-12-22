package id.warungrasa.menu
import androidx.compose.runtime.*
import id.warungrasa.domain.*
import java.math.BigDecimal
import java.time.LocalDate
import kotlinx.collections.immutable.ImmutableList
import kotlinx.coroutines.flow.Flow

data class MenuItem(val id: Long, val name: String, val price: Money, val tags: List<String>)
data class CartUiState(val items: List<MenuItem>, val total: BigDecimal, val updated: LocalDate, val note: String?)
data class FilterUiState(var query: String, var onlyOpen: Boolean, val max: Int)
data class OrderSummary(val header: String, val cart: CartUiState)
data class Badge(val label: String, val color: Long)
data class TagsUi(val tags: ImmutableList<String>)
class Paged<T>(val value: T, val page: Int)
@Immutable data class Promo(val lines: List<String>, val percent: Int)
@Stable interface CartActions { fun add(id: Long) }
interface MenuRepository { fun menu(): Flow<List<MenuItem>> }
class MenuViewModel(private val repo: MenuRepository) { var state by mutableStateOf<CartUiState?>(null) }
sealed interface MenuEvent { data class Tap(val id: Long) : MenuEvent; data object Refresh : MenuEvent }
