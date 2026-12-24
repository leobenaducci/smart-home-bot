package com.chat.app.ring

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class FamilyPeopleTest {
    private val people = listOf(FamilyPeople.Person("Mora ❤️", "+54 9 11 5550-1234"), FamilyPeople.Person("Tomi", "1155505678"))
    private fun m(title: String, sender: String = "", numbers: List<String> = emptyList(), groups: String = "") =
        FamilyPeople.matches(title, sender, numbers, people, groups)

    @Test fun `the name as saved, whatever the accents and emoji`() {
        assertTrue(m("Mora ❤️")); assertTrue(m("MÓRA")); assertTrue(m("Tomi (2 mensajes)"))
    }

    @Test fun `somebody else with the same first name is not family`() {
        assertFalse(m("Tomi plomero")); assertFalse(m("Moraes")); assertFalse(m("~ Tomi")); assertFalse(m("Vecinos", "~Tomi"))
    }

    @Test fun `by number, however it is written`() {
        assertTrue(m("+54 11 5550 1234")); assertTrue(m("011 15 5550-5678"))
        assertTrue(m("Otra cosa", numbers = listOf("+5491155501234")))
        assertFalse(m("+54 11 5550 9999")); assertFalse(FamilyPeople.samePhone("", "")); assertFalse(FamilyPeople.samePhone("911", "911"))
    }

    @Test fun `in a group, by who wrote`() {
        assertTrue(m("Vecinos (3 mensajes): Tomi")); assertTrue(m("Tomi @ Vecinos")); assertTrue(m("Vecinos", "Tomi"))
        assertFalse(m("Vecinos: Nico"))
    }

    @Test fun `or by the group`() {
        assertTrue(m("Casa Pili: Nico", groups = "Otro, casa pili")); assertTrue(m("Casa Pili (2 mensajes)", "Nico", groups = "Casa Pili"))
        assertFalse(m("Casa Pili 2: Nico", groups = "Casa Pili")); assertFalse(m("", groups = " , "))
    }
}
