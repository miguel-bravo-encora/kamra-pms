"""create_booking's `status` is an initial, pre-arrival status only.

`status` exists for Instant public booking (Requested / Pending Payment /
Confirmed). A stay created straight into Checked In / Checked Out skipped
check-in (room occupied, guest folio opened) and check-out (bill settled):
the #562 guard only caught a status *change*, not a status set at insert.
"""

from __future__ import annotations

import frappe

from kamra import api
from kamra.tests.audit_fixtures import (
	PROP_A,
	TODAY,
	AuditTestCase,
	d,
	make_property,
	make_room,
	make_room_type,
)


class TestBookingInitialStatus(AuditTestCase):
	properties = (PROP_A,)

	def setUp(self):
		super().setUp()
		self.at(TODAY, "kamra.folio", "kamra.business_date")
		make_property(PROP_A, business_date=TODAY)
		self.rt = make_room_type(PROP_A, "STD", base_price=1000)
		self.room = make_room(PROP_A, self.rt, "101")

	def book(self, n: int, **extra):
		return api.create_booking(
			property=PROP_A, room_type=self.rt, check_in_date=d(3), check_out_date=d(5),
			guest_name=f"UT Status Guest {n}", phone=f"+91 90000 6{n:04d}", **extra)

	def test_in_house_and_terminal_statuses_are_refused_at_create(self):
		for n, status in enumerate(("Checked In", "Checked Out", "Cancelled", "No Show")):
			with self.subTest(status=status):
				before = frappe.db.count("Reservation", {"property": PROP_A})
				with self.assertRaises(frappe.ValidationError):
					self.book(n, status=status)
				# refused before anything was written
				self.assertEqual(frappe.db.count("Reservation", {"property": PROP_A}), before)

	def test_initial_statuses_still_book(self):
		for n, status in enumerate(("Requested", "Confirmed"), start=10):
			with self.subTest(status=status):
				out = self.book(n, status=status)
				self.assertEqual(
					frappe.db.get_value("Reservation", out["reservation"], "status"), status)

	def test_no_status_books_confirmed(self):
		out = self.book(20)
		self.assertEqual(
			frappe.db.get_value("Reservation", out["reservation"], "status"), "Confirmed")
