package id.warungrasa.menu

import androidx.compose.runtime.*
import id.warungrasa.ds.*
import java.time.LocalDate

@Composable
fun HomeScreen(state: CartUiState, query: String) {
    // MenuList(state.items.filter { true }, onAdd = {}) used to be here
    MenuList(state.items.filter { it.name.contains(query) }, onAdd = {})
    MenuList(
        items = remember(state.items) { state.items.sortedBy { it.name } },
        onAdd = { },
    )
    CartHeader(state = state.copy(note = null))
    MenuRow(state.items.first(), onAdd = {})
    DeliveryDate(state.updated)
}

@Preview
@Composable
fun HomePreview() {
    MenuList(listOf(), onAdd = {})
}
