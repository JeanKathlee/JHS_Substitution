from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace

from django.test import SimpleTestCase, TestCase
from unittest.mock import patch

from lessons.models import (
    CourseGroup, LearningMaterial, LearningObject, LearningObjectGroup, OutlineNode,
)
from lessons.services.concept_grouper import (
    GENERIC_SECTIONS, group_material_learning_objects, section_bundles,
)
from lessons.services.embedding_service import save_learning_objects


class SectionBundleTests(SimpleTestCase):
    def test_generic_and_missing_sections_do_not_form_shared_bundles(self):
        for section in sorted(GENERIC_SECTIONS) + ["", " ", None, "1. LESSON TEXT"]:
            with self.subTest(section=section):
                objects = [SimpleNamespace(section_title=section) for _ in range(3)]
                self.assertEqual(section_bundles(objects), [[obj] for obj in objects])

    def test_fifty_fallback_objects_are_not_one_bundle(self):
        objects = [SimpleNamespace(section_title="Lesson text") for _ in range(50)]
        self.assertEqual(section_bundles(objects), [[obj] for obj in objects])

    def test_specific_sections_keep_consecutive_boundaries_and_order(self):
        objects = [
            SimpleNamespace(section_title=section)
            for section in ("1. CPU", "CPU", "RAM", "CPU")
        ]
        self.assertEqual(
            section_bundles(objects),
            [objects[:2], [objects[2]], [objects[3]]],
        )


class ConceptGrouperTests(TestCase):
    def setUp(self):
        self.course = CourseGroup.objects.create(title="Science")
        self.topic = OutlineNode.objects.create(course=self.course, title="Matter")

    def material(self, title):
        return LearningMaterial.objects.create(
            course=self.course, outline_node=self.topic, title=title,
        )

    def obj(self, material, heading, content, embedding, grouped=True):
        group = (
            LearningObjectGroup.objects.create(outline_node=self.topic, label=heading)
            if grouped else None
        )
        return LearningObject.objects.create(
            material=material, group=group, title=heading,
            section_title=heading, content=content, embedding=embedding,
        )

    def test_specific_matching_heading_still_requires_minimum_similarity(self):
        first, second = self.material("First"), self.material("Second")
        a = self.obj(first, "Comparing the Three States", "short", [1.0, 0.0])
        b = self.obj(
            second, "Comparing the Three States", "long table",
            [0.59, 0.807403], grouped=False,
        )

        group_material_learning_objects(second)
        b.refresh_from_db()

        self.assertNotEqual(b.group_id, a.group_id)
        self.assertEqual(b.grouping_content_hash, b.current_grouping_fingerprint)
        self.assertTrue(b.grouping_content_hash)

    def test_generic_matching_heading_still_requires_strong_similarity(self):
        first, second = self.material("First"), self.material("Second")
        a = self.obj(first, "Everyday Examples", "solid examples", [1.0, 0.0])
        b = self.obj(
            second, "Everyday Examples", "liquid examples",
            [0.8, 0.6], grouped=False,
        )

        group_material_learning_objects(second)
        b.refresh_from_db()

        self.assertNotEqual(b.group_id, a.group_id)

    def test_fallback_label_does_not_group_unrelated_objects_from_one_pdf(self):
        material = self.material("No detected headings")
        first = self.obj(
            material, "Lesson text", "CPU instructions", [1.0, 0.0], grouped=False,
        )
        second = self.obj(
            material, "Lesson text", "Network cables", [0.0, 1.0], grouped=False,
        )

        result = group_material_learning_objects(material)
        first.refresh_from_db()
        second.refresh_from_db()

        self.assertEqual(result, {"created_groups": 2, "joined_existing_groups": 0})
        self.assertIsNotNone(first.group_id)
        self.assertIsNotNone(second.group_id)
        self.assertNotEqual(first.group_id, second.group_id)
        self.assertEqual(first.content, "CPU instructions")
        self.assertEqual(second.content, "Network cables")

    def test_specific_heading_still_bundles_objects_from_one_pdf(self):
        material = self.material("Authored headings")
        first = self.obj(
            material, "Computer Memory", "RAM", [1.0, 0.0], grouped=False,
        )
        second = self.obj(
            material, "Computer Memory", "ROM", [0.0, 1.0], grouped=False,
        )

        result = group_material_learning_objects(material)
        first.refresh_from_db()
        second.refresh_from_db()

        self.assertEqual(result, {"created_groups": 1, "joined_existing_groups": 0})
        self.assertIsNotNone(first.group_id)
        self.assertEqual(first.group_id, second.group_id)

    def test_reprocessing_removes_only_groups_left_empty_by_this_material(self):
        first, second = self.material("First"), self.material("Second")
        old_group = LearningObjectGroup.objects.create(outline_node=self.topic, label="Old")
        shared_group = LearningObjectGroup.objects.create(outline_node=self.topic, label="Shared")
        LearningObject.objects.create(material=first, group=old_group, title="Old")
        LearningObject.objects.create(material=first, group=shared_group, title="Shared")
        LearningObject.objects.create(material=second, group=shared_group, title="Shared")

        with patch("lessons.services.embedding_service.embed_learning_objects", return_value={}):
            save_learning_objects(first, [{"draft_id": "object_1", "title": "New", "content": "New text"}])

        self.assertFalse(LearningObjectGroup.objects.filter(pk=old_group.pk).exists())
        self.assertTrue(LearningObjectGroup.objects.filter(pk=shared_group.pk).exists())
        self.assertEqual(first.learning_objects.count(), 1)

    def test_first_upload_creates_group_without_debug_output(self):
        material = self.material("First upload")
        obj = self.obj(material, "Solid", "A solid keeps its shape.", [1.0, 0.0], grouped=False)
        output = StringIO()

        with redirect_stdout(output):
            group_material_learning_objects(material)

        obj.refresh_from_db()
        self.assertIsNotNone(obj.group_id)
        self.assertEqual(output.getvalue(), "")
